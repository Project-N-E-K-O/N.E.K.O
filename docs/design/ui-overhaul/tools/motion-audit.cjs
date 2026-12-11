// 动效自查：在真页面上量两件事。
//   1. 每个弹层弹出、收起的时候有没有过渡（逐帧记透明度、位移、正在跑的动画）。
//   2. 每个能点的东西，鼠标移上去、按下去，样子有没有变（用调试协议强制 :hover / :active，不真的点下去）。
// 和 probe.cjs 一样不建聊天连接、不改真实设置。
// 用法：node motion-audit.cjs [light|dark] [surfaces|press|all]
const fs = require('fs');
const { chromium } = require(require("path").join(__dirname, "..", "..", "..", "..", "frontend", "plugin-manager", "node_modules", "playwright"));

// 开发后端的地址；后端跑在别的端口（或是给工作区单独起的）时用 NEKO_UI_BASE 指过去
const BASE = process.env.NEKO_UI_BASE || 'http://127.0.0.1:48911';
const theme = process.argv[2] || 'light';
const mode = process.argv[3] || 'all';
const seedAll = JSON.parse(fs.readFileSync(require("path").join(__dirname, "ls-seed.json"), 'utf8'));
const P = 'live2d';
// 真后端给不出来的状态（喵宇宙登录后有好友）用固定画面那份计划里的假数据
const MOCK = (() => { try { return JSON.parse(fs.readFileSync(require('path').join(__dirname, 'plan-selfcheck.json'), 'utf8')).find((item) => item.mock).mock; } catch (_) { return {}; } })();

async function openPage(browser) {
  const ctx = await browser.newContext({ viewport: { width: 1600, height: 900 }, locale: 'zh-CN', colorScheme: theme, deviceScaleFactor: 1 });
  await ctx.addInitScript(([seedObj, isDark]) => {
    try {
      if (!sessionStorage.getItem('__seeded')) {
        for (const [k, v] of Object.entries(seedObj)) localStorage.setItem(k, v);
        localStorage.setItem('neko-dark-mode', isDark ? 'true' : 'false');
        sessionStorage.setItem('__seeded', '1');
      }
    } catch (_) {}
    window.open = () => ({ closed: false, focus() {}, close() {} });
  }, [seedAll, theme === 'dark']);
  const page = await ctx.newPage();
  await page.routeWebSocket(/.*/, () => {});
  await page.route('**/*', async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (req.method() === 'GET' && MOCK[url.pathname]) return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(MOCK[url.pathname]) });
    if (req.method() !== 'GET' && url.pathname.startsWith('/api/')) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: '{"success":true}' });
    }
    if (url.pathname === '/test' && req.resourceType() === 'document') {
      const resp = await route.fetch();
      let body = await resp.text();
      body = body.replace(/<body class="([^"]*subtitle-web-host[^"]*)"(?![^>]*data-initial-chat-surface-mode)/, '<body class="$1" data-initial-chat-surface-mode="compact"');
      return route.fulfill({ response: resp, body });
    }
    return route.continue();
  });
  page.on('pageerror', (e) => console.log('PAGEERROR ' + String(e).split('\n')[0].slice(0, 200)));
  await page.goto(BASE + '/test', { waitUntil: 'domcontentloaded', timeout: 30000 });
  await page.waitForTimeout(10000);
  return { ctx, page };
}

const showBar = (page) => page.evaluate((p) => { document.getElementById(p + '-floating-buttons').style.display = 'flex'; }, P);

// ── 1. 弹层的弹出和收起 ─────────────────────────────────────
// 在页面里逐帧记录；selector 可以还不存在。
async function startTrace(page, selector, ms) {
  await page.evaluate(([sel, duration]) => {
    const frames = [];
    const t0 = performance.now();
    const names = new Set();
    function tick() {
      const t = performance.now() - t0;
      const el = document.querySelector(sel);
      if (!el || !el.isConnected) frames.push({ t, present: false });
      else {
        const cs = getComputedStyle(el);
        const r = el.getBoundingClientRect();
        // 根和它上面几层里最小的透明度：有的弹层是外面一层在淡
        let op = Number(cs.opacity);
        let node = el.parentElement;
        for (let i = 0; node && i < 3; i++, node = node.parentElement) op = Math.min(op, Number(getComputedStyle(node).opacity));
        frames.push({ t, present: true, shown: cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 0, op,
          rect: [r.left, r.top, r.width, r.height].map((v) => Math.round(v * 10) / 10).join(',') });
        el.getAnimations({ subtree: true }).forEach((a) => {
          const timing = a.effect && a.effect.getComputedTiming();
          if (!timing || !isFinite(timing.endTime) || a.playState !== 'running') return;
          const target = a.effect.target;
          const who = target === el ? '根' : (target.className && target.className.baseVal !== undefined ? target.className.baseVal : String(target.className || target.tagName)).split(' ')[0];
          names.add((a.animationName || ('过渡:' + a.transitionProperty)) + '@' + who + (a.effect.pseudoElement || ''));
        });
      }
      if (t < duration) requestAnimationFrame(tick);
      else window.__trace = { frames, names: Array.from(names) };
    }
    window.__trace = null;
    requestAnimationFrame(tick);
  }, [selector, ms]);
}

async function endTrace(page, ms) {
  await page.waitForTimeout(ms + 250);
  return page.evaluate(() => window.__trace);
}

function summarize(trace, kind) {
  if (!trace) return '没拿到数据';
  const f = trace.frames;
  const vis = (x) => x.present && x.shown && x.op > 0.01;
  const first = f.findIndex((x) => (kind === 'open' ? vis(x) : !vis(x)));
  if (first < 0) return kind === 'open' ? '没出现' : '没消失';
  const partial = f.filter((x) => x.present && x.shown && x.op > 0.01 && x.op < 0.99);
  const rects = new Set(f.filter(vis).map((x) => x.rect));
  let span = 0;
  if (kind === 'open') {
    // 从第一次看得见，到透明度和位置都不再变
    let last = first;
    for (let i = first + 1; i < f.length; i++) if (vis(f[i]) && (f[i].op !== f[i - 1].op || f[i].rect !== f[i - 1].rect)) last = i;
    span = Math.round(f[last].t - f[first].t);
  } else {
    // 从开始变化，到看不见
    let start = 0;
    for (let i = 1; i <= first; i++) if (f[i].op !== f[i - 1].op || f[i].rect !== f[i - 1].rect || f[i].present !== f[i - 1].present) { start = i - 1; break; }
    span = Math.round(f[first].t - f[start].t);
  }
  const finite = trace.names.filter((n) => !/scrollhint|twinkle|orb-live/.test(n));
  const moving = partial.length > 1 || rects.size > 2 || finite.length > 0;
  return `${moving ? '有过渡' : '瞬间'}｜历时约 ${span}ms｜半透明帧 ${partial.length}｜位置变化 ${rects.size}｜${finite.slice(0, 6).join('、') || '没有在跑的动画'}`;
}

async function traced(page, label, selector, kind, action, ms = 900) {
  await startTrace(page, selector, ms);
  await page.waitForTimeout(60);
  await action();
  const trace = await endTrace(page, ms);
  console.log(`  ${label}：${summarize(trace, kind)}`);
}

async function auditSurfaces(page) {
  console.log(`\n== 弹层的弹出和收起（${theme}）`);
  const center = async (sel) => {
    const box = await page.evaluate((s) => { const r = document.querySelector(s).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }, sel);
    return box;
  };
  const clickAt = async (sel) => { const [x, y] = await center(sel); await page.mouse.move(x, y); await page.mouse.down(); await page.mouse.up(); };

  // 圆钮栏：鼠标移到她身上出现
  const model = await page.evaluate(() => { const b = window.live2dManager.currentModel.getBounds(); return [b.left + b.width / 2, b.top + b.height * 0.45]; });
  await page.mouse.move(200, 200);
  await page.evaluate((p) => { document.getElementById(p + '-floating-buttons').style.display = 'none'; }, P);
  await traced(page, '圆钮栏 出现', `#${P}-floating-buttons`, 'open', () => page.mouse.move(model[0], model[1], { steps: 8 }), 1400);
  await traced(page, '锁 出现', `#${P}-lock-icon`, 'open', async () => { await page.mouse.move(200, 200); await page.evaluate((p) => { document.getElementById(p + '-floating-buttons').style.display = 'none'; document.getElementById(p + '-lock-icon').style.display = 'none'; }, P); await page.mouse.move(model[0], model[1], { steps: 8 }); }, 1600);
  await traced(page, '圆钮栏 收起（鼠标移开后等它自己收）', `#${P}-floating-buttons`, 'close', () => page.mouse.move(200, 200, { steps: 8 }), 7500);

  // 快捷面板
  await showBar(page);
  await traced(page, '快捷面板 弹出', `#${P}-popup-settings`, 'open', () => clickAt(`#${P}-btn-settings`));
  await traced(page, '快捷面板 收起（再点一下圆钮）', `#${P}-popup-settings`, 'close', () => clickAt(`#${P}-btn-settings`));
  await showBar(page);
  await clickAt(`#${P}-btn-settings`); await page.waitForTimeout(700);
  await traced(page, '快捷面板 收起（点空白处）', `#${P}-popup-settings`, 'close', async () => { await page.mouse.move(300, 300); await page.mouse.down(); await page.mouse.up(); });

  // 设置窗口
  await showBar(page);
  await clickAt(`#${P}-btn-settings`); await page.waitForTimeout(700);
  await traced(page, '设置窗口 弹出（点「设置」磁贴）·遮罩', '#neko-settings-window', 'open', () => clickAt(`#${P}-menu-all-settings`));
  await page.evaluate(() => window.NekoAvatarMenu.closeSettings()); await page.waitForTimeout(700);
  await traced(page, '设置窗口 弹出·卡片', '#neko-settings-window .nk-set', 'open', () => page.evaluate((p) => { window.NekoAvatarMenu.openSettings(window.live2dManager, p, 'chat'); }, P));
  await traced(page, '设置窗口 切换分区·内容', '#neko-settings-window .nk-set__pane', 'open', () => page.evaluate(() => { const items = document.querySelectorAll('#neko-settings-window .nk-rail__item, #neko-settings-window .nk-set__nav button'); items[2].click(); }));
  await traced(page, '设置窗口 收起（点关闭钮）·卡片', '.nk-set-scrim .nk-set', 'close', () => page.evaluate(() => document.querySelector('#neko-settings-window .nk-winbtn--close').click()));
  await page.evaluate((p) => { window.NekoAvatarMenu.openSettings(window.live2dManager, p, 'chat'); }, P); await page.waitForTimeout(700);
  await traced(page, '设置窗口 收起（按 Esc）·遮罩', '.nk-set-scrim', 'close', () => page.keyboard.press('Escape'));
  await page.evaluate((p) => { window.NekoAvatarMenu.openSettings(window.live2dManager, p, 'chat'); }, P); await page.waitForTimeout(700);
  await traced(page, '设置窗口 收起（点窗口外面）·卡片', '.nk-set-scrim .nk-set', 'close', async () => { await page.mouse.move(120, 120); await page.mouse.down(); await page.mouse.up(); });
  // 收起动效还没播完就再打开：旧的要马上让位，页面上只能有一个窗口
  await page.evaluate((p) => { window.NekoAvatarMenu.openSettings(window.live2dManager, p, 'chat'); }, P); await page.waitForTimeout(600);
  const reopen = await page.evaluate((p) => { window.NekoAvatarMenu.closeSettings(); const during = document.querySelectorAll('.nk-set-scrim').length; window.NekoAvatarMenu.openSettings(window.live2dManager, p, 'chat'); return { during, after: document.querySelectorAll('.nk-set-scrim').length, withId: document.querySelectorAll('#neko-settings-window').length, open: window.NekoAvatarMenu.isSettingsOpen() }; }, P);
  console.log('  设置窗口 收起中马上再打开：' + JSON.stringify(reopen));
  await page.evaluate(() => window.NekoAvatarMenu.closeSettings()); await page.waitForTimeout(500);
  console.log('  设置窗口 收完以后页面上剩几个：' + await page.evaluate(() => document.querySelectorAll('.nk-set-scrim').length));

  // 语音面板和它的子窗
  await showBar(page);
  await traced(page, '语音面板 弹出', `#${P}-popup-mic`, 'open', () => clickAt(`.${P}-trigger-btn`));
  const actions = await page.evaluate((p) => Array.from(document.querySelectorAll(`#${p}-popup-mic [data-neko-mic-main-action]`)).map((b) => b.dataset.nekoMicMainAction), P);
  console.log('  （语音面板的行：' + actions.join('、') + '）');
  const pick = actions.find((a) => /device/.test(a)) || actions[0];
  await traced(page, `语音面板子窗 弹出（${pick}）`, '.neko-mic-subwindow', 'open', () => clickAt(`#${P}-popup-mic [data-neko-mic-main-action="${pick}"]`));
  await traced(page, '语音面板子窗 收起（点关闭钮）', '.neko-mic-subwindow, [data-nk-ghost]', 'close', () => page.evaluate(() => { const b = document.querySelector('.neko-mic-subwindow .nk-winbtn--close'); if (b) b.click(); }));
  console.log('  语音面板子窗 收完以后替身剩几个：' + await page.evaluate(() => document.querySelectorAll('[data-nk-ghost]').length));
  // 同一个子窗只是重画内容时不该重播进场
  await clickAt(`#${P}-popup-mic [data-neko-mic-main-action="${pick}"]`); await page.waitForTimeout(700);
  const rerender = await page.evaluate(() => { const before = document.querySelector('.neko-mic-subwindow'); return before ? before.classList.contains('nk-surface-enter') : null; });
  console.log('  语音面板子窗 新打开的带进场类：' + rerender);
  await traced(page, '语音面板 收起', `#${P}-popup-mic`, 'close', () => clickAt(`.${P}-trigger-btn`));

  // 喵能力小面板
  await showBar(page);
  await clickAt(`#${P}-btn-settings`); await page.waitForTimeout(700);
  // 喵能力磁贴平时开的是独立窗口；页面里的小面板是开不了窗口时的退路，这里直接调它
  await page.evaluate((p) => window.live2dManager.closePopupById && window.live2dManager.closePopupById('settings'), P); await page.waitForTimeout(500);
  await traced(page, '喵能力小面板 弹出', `#${P}-popup-agent`, 'open', () => page.evaluate((p) => window.live2dManager.showPopup('agent', document.getElementById(p + '-popup-agent')), P), 1200);
  await traced(page, '喵能力小面板 收起', `#${P}-popup-agent`, 'close', () => page.evaluate(() => window.live2dManager.closePopupById('agent')), 1200);

  // 喵宇宙面板（点星球圆钮）
  await showBar(page);
  await traced(page, '喵宇宙面板 弹出', '.neko-social-hub-layer:not([hidden]) .neko-social-hub-panel', 'open', () => page.evaluate(() => window.nekoSocialHub.open()), 3200);
  await traced(page, '喵宇宙面板 收起', '.neko-social-hub-layer:not([hidden]) .neko-social-hub-panel, body > .neko-social-hub-panel[data-nk-ghost]', 'close', () => page.evaluate(() => window.nekoSocialHub.close()), 1200);
  console.log('  喵宇宙面板 收完以后替身剩几个：' + await page.evaluate(() => document.querySelectorAll('[data-nk-ghost]').length));

  // 通话时的两颗小钮
  await showBar(page);
  await traced(page, '通话小钮 出现', `#${P}-floating-buttons .nk-orb-mini`, 'open', () => page.evaluate(() => window.live2dManager.setButtonActive('mic', true)));
  await traced(page, '通话小钮 消失', `#${P}-floating-buttons .nk-orb-mini`, 'close', () => page.evaluate(() => window.live2dManager.setButtonActive('mic', false)));
}

// ── 2. 悬停和按下 ───────────────────────────────────────────
const PROPS = ['transform', 'scale', 'translate', 'box-shadow', 'background-color', 'background-image', 'filter', 'opacity', 'border-top-color', 'color', 'outline-color', 'width', 'left'];

async function snapshot(page, id) {
  return page.evaluate(([auditId, props]) => {
    const root = document.querySelector(`[data-audit-id="${auditId}"]`);
    if (!root) return null;
    const out = {};
    const nodes = [root].concat(Array.from(root.querySelectorAll('*')).slice(0, 30));
    nodes.forEach((node, index) => {
      ['', '::before', '::after'].forEach((pseudo) => {
        const cs = getComputedStyle(node, pseudo || null);
        if (pseudo && (cs.content === 'none' || cs.content === 'normal')) return;
        props.forEach((prop) => { out[`${index}${pseudo}|${prop}`] = cs.getPropertyValue(prop); });
      });
    });
    return out;
  }, [id, PROPS]);
}

function diff(a, b) {
  if (!a || !b) return ['（元素中途没了）'];
  const changed = new Set();
  Object.keys(b).forEach((key) => { if (a[key] !== b[key]) changed.add(key.split('|')[1]); });
  return Array.from(changed);
}

async function auditPress(page, cdp, rootLabel, rootSelector, restInside) {
  const restPoint = async () => {
    if (!restInside) return [40, 40];
    const p = await page.evaluate((sel) => { const r = document.querySelector(sel); if (!r) return null; const b = r.getBoundingClientRect(); return [b.left + 40, b.top + 18]; }, rootSelector);
    return p || [40, 40];
  };
  // 这个范围里所有「看起来能点」的东西：按钮、输入，以及鼠标指针是小手且上一层不是小手的元素；同一种只查第一个
  const targets = await page.evaluate(([sel, label]) => {
    const root = document.querySelector(sel);
    if (!root) return [];
    const seen = new Set();
    const found = [];
    const all = [root].concat(Array.from(root.querySelectorAll('*')));
    all.forEach((el) => {
      const cs = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      if (cs.display === 'none' || cs.visibility === 'hidden' || r.width < 6 || r.height < 6 || cs.pointerEvents === 'none') return;
      const tag = el.tagName.toLowerCase();
      const control = tag === 'button' || tag === 'input' || tag === 'a' || el.getAttribute('role') === 'button';
      const parentPointer = el.parentElement && getComputedStyle(el.parentElement).cursor === 'pointer';
      if (!control && !(cs.cursor === 'pointer' && !parentPointer)) return;
      if (el.disabled) return;
      const cls = (typeof el.className === 'string' ? el.className : '').split(/\s+/).filter(Boolean).slice(0, 3).join('.');
      let state = '';
      if (tag === 'input') state = `[${el.type}${el.checked ? ':开' : ''}]`;
      if (el.getAttribute('aria-selected') === 'true' || el.getAttribute('aria-pressed') === 'true' || el.getAttribute('aria-checked') === 'true' || el.getAttribute('aria-current') || el.dataset.active === 'true' || el.classList.contains('is-active')) state += '(选中)';
      const key = `${tag}.${cls}${state}`;
      if (seen.has(key)) return;
      seen.add(key);
      const id = `${label}-${found.length}`;
      el.setAttribute('data-audit-id', id);
      found.push({ id, key, text: (el.getAttribute('aria-label') || el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 14) });
    });
    return found;
  }, [rootSelector, rootLabel]);

  const { root } = await cdp.send('DOM.getDocument', { depth: 0 });
  for (const target of targets) {
    const { nodeId } = await cdp.send('DOM.querySelector', { nodeId: root.nodeId, selector: `[data-audit-id="${target.id}"]` });
    if (!nodeId) continue;
    const box = await page.evaluate((id) => { const el = document.querySelector(`[data-audit-id="${id}"]`); if (!el || !el.isConnected) return null; el.scrollIntoView({ block: 'nearest' }); const r = el.getBoundingClientRect(); return { x: r.left, y: r.top, w: r.width, h: r.height }; }, target.id);
    if (!box || box.w < 2) continue;
    const clip = { x: Math.max(0, box.x - 8), y: Math.max(0, box.y - 8), width: box.w + 16, height: box.h + 16 };
    const shot = async () => (await page.screenshot({ clip })).toString('base64');
    { const [rx, ry] = await restPoint(); await page.mouse.move(rx, ry); }
    await page.waitForTimeout(450);
    const rest = await snapshot(page, target.id);
    const restShot = await shot();
    // 悬停：真的把鼠标移上去
    await page.mouse.move(box.x + box.w / 2, box.y + box.h / 2, { steps: 3 });
    await page.waitForTimeout(650);
    const hover = await snapshot(page, target.id);
    const hoverShot = await shot();
    // 按下：不真的点，强制 :active
    await cdp.send('CSS.forcePseudoState', { nodeId, forcedPseudoClasses: ['hover', 'active'] });
    await page.waitForTimeout(650);
    const active = await snapshot(page, target.id);
    const activeShot = await shot();
    await cdp.send('CSS.forcePseudoState', { nodeId, forcedPseudoClasses: [] });
    { const [rx, ry] = await restPoint(); await page.mouse.move(rx, ry); }
    await page.waitForTimeout(150);
    const h = diff(rest, hover);
    const a = diff(hover, active);
    if (!h.length && hoverShot !== restShot) h.push('（画面有变化）');
    if (!a.length && activeShot !== hoverShot) a.push('（画面有变化）');
    const flag = (!h.length ? '【悬停没反应】' : '') + (!a.length ? '【按下没反应】' : '');
    console.log(`  ${flag || '好'}  ${target.key}「${target.text}」  悬停:${h.join(',') || '无'}  按下:${a.join(',') || '无'}`);
  }
}

(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true, args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--mute-audio'] });
  const { ctx, page } = await openPage(browser);
  try {
    if (mode === 'all' || mode === 'surfaces') await auditSurfaces(page);
    if (mode === 'all' || mode === 'press') {
      console.log(`\n== 悬停和按下（${theme}）`);
      const cdp = await ctx.newCDPSession(page);
      await cdp.send('DOM.enable');
      await cdp.send('CSS.enable');
      // 关掉关键帧动画，只留过渡：不然一直在闪的小星、小三角会被当成「有变化」
      await page.addStyleTag({ content: '*, *::before, *::after { animation: none !important; } canvas { visibility: hidden !important; }' });
      const center = async (sel) => page.evaluate((s) => { const r = document.querySelector(s).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }, sel);
      const clickAt = async (sel) => { const [x, y] = await center(sel); await page.mouse.move(x, y); await page.mouse.down(); await page.mouse.up(); await page.mouse.move(250, 250); };

      await showBar(page);
      await page.evaluate(() => window.live2dManager.setButtonActive('mic', true)); await page.waitForTimeout(600);
      console.log(' [圆钮栏（通话中）]'); await auditPress(page, cdp, 'bar', `#${P}-floating-buttons`);
      await page.evaluate((p) => { document.getElementById(p + '-lock-icon').style.display = 'block'; }, P);
      console.log(' [锁]'); await auditPress(page, cdp, 'lock', `#${P}-lock-icon`);
      await page.evaluate(() => window.live2dManager.setButtonActive('mic', false));

      await showBar(page); await clickAt(`#${P}-btn-settings`); await page.waitForTimeout(800);
      console.log(' [快捷面板]'); await auditPress(page, cdp, 'quick', `#${P}-popup-settings`);

      await page.evaluate((p) => { window.NekoAvatarMenu.openSettings(window.live2dManager, p, 'chat'); }, P); await page.waitForTimeout(800);
      console.log(' [设置窗口·对话]'); await auditPress(page, cdp, 'set-chat', '#neko-settings-window');
      for (const section of ['voice', 'avatar', 'privacy', 'character', 'appearance', 'social', 'advanced', 'desktop']) {
        await page.evaluate(([p, s]) => { window.NekoAvatarMenu.openSettings(window.live2dManager, p, s); }, [P, section]); await page.waitForTimeout(600);
        console.log(` [设置窗口·${section}]`); await auditPress(page, cdp, 'set-' + section, '#neko-settings-window .nk-set__pane');
      }
      await page.evaluate(() => window.NekoAvatarMenu.closeSettings()); await page.waitForTimeout(500);

      await page.evaluate(() => window.nekoSocialHub.open()); await page.waitForTimeout(2800);
      console.log(' [喵宇宙]'); await auditPress(page, cdp, 'hub', '.neko-social-hub-panel', true);
      await page.evaluate(() => window.nekoSocialHub.close()); await page.waitForTimeout(600);

      await showBar(page); await clickAt(`.${P}-trigger-btn`); await page.waitForTimeout(1500);
      console.log(' [语音面板]'); await auditPress(page, cdp, 'mic', `#${P}-popup-mic`);
      const actions = await page.evaluate((p) => Array.from(document.querySelectorAll(`#${p}-popup-mic [data-neko-mic-main-action]`)).map((b) => b.dataset.nekoMicMainAction), P);
      for (const action of actions) {
        await page.evaluate(([p, a]) => document.querySelector(`#${p}-popup-mic [data-neko-mic-main-action="${a}"]`).click(), [P, action]);
        await page.waitForTimeout(900);
        const has = await page.evaluate(() => !!document.querySelector('.neko-mic-subwindow'));
        if (!has) continue;
        console.log(` [语音面板子窗·${action}]`); await auditPress(page, cdp, 'sub-' + action, '.neko-mic-subwindow', true);
      }
    }
  } catch (e) {
    console.log('FATAL ' + String(e).split('\n').slice(0, 3).join(' | '));
  }
  await ctx.close();
  await browser.close();
})();
