// 门禁：弹层打开的过程里不许闪滚动条。
//
// 为什么要查：快捷面板里的内容进场时从下面 8px 浮上来，面板自己是会滚动的容器；
// 挪过位置的盒子也算进内容高度，进场那零点几秒里内容比容器多出 2px，滚动条闪一下又消失。静态截图拍不到，
// 只有逐帧看才看得到。
//
// 这个脚本逐帧看每个弹层打开的过程：哪个会滚动的容器在某一帧里「内容超出」，而停稳以后并不超出（或者超出得比停稳时多），
// 就算闪了，退出码 1。
//
// 用法：node scroll-flash.cjs [light|dark|both]     默认 light，一次半分钟左右；提交前跑 both
//       node scroll-flash.cjs [light|dark|both] --shell   看桌面端才有的那些：注入一个假的桌面壳（见 probe.cjs），
//                                                  按独立设置窗口的建法打开十一个分区、展开折叠组。不带这个开关时看的和以前一样
// 什么时候跑：改了进场动效、改了会滚动的容器、往面板里加减了内容以后（见 00-design-language.md 第五节「自查」）
//
// 借 probe.cjs 开页面（不建聊天连接、不改真实设置），所以后端要在 48911 上跑着（别的地址用环境变量 NEKO_UI_BASE 指过去）。
const fs = require('fs');
const os = require('os');
const path = require('path');
const { spawnSync } = require('child_process');

const args = process.argv.slice(2);
const shellMode = args.includes('--shell');
const mode = args.find((value) => !value.startsWith('-')) || 'light';
const themes = mode === 'both' ? ['light', 'dark'] : [mode === 'dark' ? 'dark' : 'light'];

// 在页面里跑。量的是「真正画到屏幕上的每一帧」：
//   - 从打开的动作之后才开始量（动作之前面板里是什么样不算，比如从一个要滚动的分区切到不用滚动的分区）；
//   - 每一帧画完以后量一次（在 requestAnimationFrame 里发一条消息，消息到的时候这一帧已经画完）。
//     不能用定时器量：页面脚本分几步改内容、下一帧之前又调整回来的中间状态并不会画出来，定时器却量得到，会误报。
const SAMPLER = `(() => {
  const records = new Map();
  let frames = 0;
  let started = 0;
  let stopped = false;
  const nameOf = (el) => {
    const cls = typeof el.className === 'string' ? el.className.trim().split(' ').filter(Boolean).slice(0, 3).join('.') : '';
    return el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') + (cls ? '.' + cls : '');
  };
  const scrolls = (value) => value === 'auto' || value === 'scroll';
  const sample = () => {
    const at = Math.round(performance.now() - started);
    const all = document.body.querySelectorAll('*');
    const overNow = new Set();
    for (let i = 0; i < all.length; i += 1) {
      const el = all[i];
      const overY = el.scrollHeight - el.clientHeight;
      const overX = el.scrollWidth - el.clientWidth;
      if (overY <= 0 && overX <= 0) continue;
      const style = getComputedStyle(el);
      const y = overY > 0 && scrolls(style.overflowY) ? overY : 0;
      const x = overX > 0 && scrolls(style.overflowX) ? overX : 0;
      if (!y && !x) continue;
      let rec = records.get(el);
      if (!rec) { rec = { name: nameOf(el), maxY: 0, maxX: 0, first: at, last: at, nowY: 0, nowX: 0 }; records.set(el, rec); }
      rec.maxY = Math.max(rec.maxY, y);
      rec.maxX = Math.max(rec.maxX, x);
      rec.last = at;
      rec.nowY = y;
      rec.nowX = x;
      overNow.add(el);
    }
    records.forEach((rec, el) => { if (!overNow.has(el)) { rec.nowY = 0; rec.nowX = 0; } });
  };
  const channel = new MessageChannel();
  const nextFrame = () => { if (!stopped) requestAnimationFrame(() => channel.port2.postMessage(0)); };
  channel.port1.onmessage = () => { frames += 1; sample(); nextFrame(); };
  window.__scrollFlashStart = (action) => {
    started = performance.now();
    (0, eval)(action);
    nextFrame();
    return 1;
  };
  window.__scrollFlashReport = () => {
    stopped = true;
    sample();
    const flashes = [];
    records.forEach((rec, el) => {
      if (!el.isConnected) return;
      // 停稳以后的超出量就是最后这一次量到的；进场过程里比它多，就是闪了
      const flashY = rec.maxY > rec.nowY ? rec.maxY - rec.nowY : 0;
      const flashX = rec.maxX > rec.nowX ? rec.maxX - rec.nowX : 0;
      if (flashY || flashX) flashes.push({ name: rec.name, flashY, flashX, restY: rec.nowY, restX: rec.nowX, from: rec.first, to: rec.last });
    });
    return { frames, flashes };
  };
  return 1;
})()`;

// 她的模型一直在重画，设置窗口背后还有一层模糊，无头浏览器里一秒只有二三十帧；
// 先把模型停掉、把模糊关掉（都不影响排版），量的时候接近一秒六十帧，短的闪动才不会漏
const STOP_MODEL = "(() => { try { if (window.PIXI && PIXI.Ticker && PIXI.Ticker.shared) PIXI.Ticker.shared.stop(); } catch (_) {} try { const m = window.live2dManager; const app = m && (m.pixi_app || m.app); if (app && app.ticker) app.ticker.stop(); } catch (_) {} const st = document.createElement('style'); st.textContent = '*, *::before, *::after { backdrop-filter: none !important; -webkit-backdrop-filter: none !important; }'; document.head.appendChild(st); return 1; })()";

const SHOW_BAR = "(() => { const bar = document.getElementById('live2d-floating-buttons'); if (bar) bar.style.display = 'flex'; const lock = document.getElementById('live2d-lock-icon'); if (lock) lock.style.display = 'block'; })()";
const openSettings = (section) => `window.NekoAvatarMenu.openSettings(window.live2dManager, 'live2d', '${section}') && 1`;
const CLOSE_SETTINGS = 'window.NekoAvatarMenu.closeSettings() || 1';
const TOGGLE_QUICK = "document.getElementById('live2d-btn-settings').click()";
const TOGGLE_VOICE = "document.querySelector('.live2d-trigger-btn').click()";
const subwindow = (key) => `document.querySelector('#live2d-popup-mic [data-neko-mic-main-action="${key}"]').click()`;
// 喵宇宙读得慢时先出转圈，读完再换成内容、面板长高。把读取挂住，等转圈出来以后再放行，看换内容的那一下。
// 挂住的读取排成队，放行、收尾时全放（中途可能还有一次静默刷新的读取，只放最后一个会把打开时那次永远挂着）
const HOLD_HUB = "(() => { if (!window.__nekoRealFetch) window.__nekoRealFetch = window.fetch; const real = window.__nekoRealFetch; window.__nekoHeldHub = window.__nekoHeldHub || []; window.__nekoReleaseHub = () => window.__nekoHeldHub.splice(0).forEach((go) => go()); window.fetch = (url, opts) => String(url).includes('/api/community/visit-hub') ? new Promise((resolve) => { window.__nekoHeldHub.push(() => resolve(real(url, opts))); }) : real(url, opts); return 1; })()";
const UNHOLD_HUB = '(() => { if (window.__nekoRealFetch) window.fetch = window.__nekoRealFetch; if (window.__nekoReleaseHub) window.__nekoReleaseHub(); return 1; })()';
// 读完、换完：转圈没了，换内容的进场也播完了
const HUB_SETTLED = "!document.querySelector('.neko-social-hub-panel .is-loading') && !document.querySelector('.neko-social-hub-panel .nk-swap-enter, .neko-social-hub-panel .nk-swap-leaving')";

// [名字, 打开之前要做的准备, 打开的动作, 看完以后的收尾, 可选：要等到成立才算看完的条件]
const SURFACES = [
  ['快捷面板', [], TOGGLE_QUICK, [TOGGLE_QUICK]],
  ['语音面板', [], TOGGLE_VOICE, []],
  ['语音子窗：屏幕', [], subwindow('screen'), []],
  ['语音子窗：麦克风', [], subwindow('device'), []],
  ['语音子窗：播放设备', [], subwindow('speaker-device'), [TOGGLE_VOICE]],
  ['设置 · 对话', [], openSettings('chat'), []],
  ['设置：切到形象', [], "document.querySelector('.nk-set__navbtn[data-nk-nav=avatar]').click()", []],
  ['设置：切到进阶', [], "document.querySelector('.nk-set__navbtn[data-nk-nav=advanced]').click()", [CLOSE_SETTINGS]],
  ['设置 · 语音', [], openSettings('voice'), [CLOSE_SETTINGS]],
  ['设置 · 形象', [], openSettings('avatar'), [CLOSE_SETTINGS]],
  ['设置 · 隐私', [], openSettings('privacy'), [CLOSE_SETTINGS]],
  ['设置 · 角色', [], openSettings('character'), [CLOSE_SETTINGS]],
  ['设置 · 外观', [], openSettings('appearance'), [CLOSE_SETTINGS]],
  ['设置 · 喵宇宙', [], openSettings('social'), [CLOSE_SETTINGS]],
  ['设置 · 进阶', [], openSettings('advanced'), [CLOSE_SETTINGS]],
  ['设置 · 桌面', [], openSettings('desktop'), [CLOSE_SETTINGS]],
  ['喵宇宙面板', [], 'window.nekoSocialHub.open()', ['window.nekoSocialHub.close()']],
  ['喵宇宙面板：转圈以后读完', [HOLD_HUB, 'window.nekoSocialHub.open()'], 'window.__nekoReleaseHub()', ['window.nekoSocialHub.close()', UNHOLD_HUB], HUB_SETTLED],
];

// ── 有壳的时候（--shell）────────────────────────────────
// 测试页上注入假壳，按独立设置窗口的建法打开（管理器传 null）。折叠组展开也是内容突然变高的时刻，一并看
const openShellSettings = (section) => `window.NekoAvatarMenu.openSettings(null, 'live2d', '${section}') && 1`;
const unfold = (title) => `Array.from(document.querySelectorAll('.nk-set__section:not([hidden]) .nk-disclosure__head')).filter((head) => head.querySelector('.nk-disclosure__title').textContent.trim() === ${JSON.stringify(title)}).forEach((head) => head.click())`;
const SHELL_SURFACES = [
  ['设置（有壳）· 对话', [], openShellSettings('chat'), []],
  ['设置（有壳）：切到桌面', [], "document.querySelector('.nk-set__navbtn[data-nk-nav=desktop]').click()", []],
  ['设置（有壳）：切到快捷键', [], "document.querySelector('.nk-set__navbtn[data-nk-nav=hotkeys]').click()", []],
  ['设置（有壳）：切到关于', [], "document.querySelector('.nk-set__navbtn[data-nk-nav=about]').click()", [CLOSE_SETTINGS]],
  ['设置（有壳）· 语音', [], openShellSettings('voice'), [CLOSE_SETTINGS]],
  ['设置（有壳）· 形象', [], openShellSettings('avatar'), [CLOSE_SETTINGS]],
  ['设置（有壳）· 隐私', [], openShellSettings('privacy'), [CLOSE_SETTINGS]],
  ['设置（有壳）· 角色', [], openShellSettings('character'), [CLOSE_SETTINGS]],
  ['设置（有壳）· 外观', [], openShellSettings('appearance'), [CLOSE_SETTINGS]],
  ['设置（有壳）· 喵宇宙', [], openShellSettings('social'), [CLOSE_SETTINGS]],
  ['设置（有壳）· 进阶', [], openShellSettings('advanced'), [CLOSE_SETTINGS]],
  ['设置（有壳）· 桌面', [], openShellSettings('desktop'), []],
  ['设置（有壳）· 桌面：展开「开屏动画」', [], unfold('开屏动画'), []],
  ['设置（有壳）· 桌面：展开「改了要重启」', [], unfold('改了要重启'), [CLOSE_SETTINGS]],
  ['设置（有壳）· 快捷键', [], openShellSettings('hotkeys'), [CLOSE_SETTINGS]],
  ['设置（有壳）· 关于', [], openShellSettings('about'), [CLOSE_SETTINGS]],
];
const surfaces = shellMode ? SHELL_SURFACES : SURFACES;

const steps = [{ eval: SHOW_BAR }, { wait: 900 }, { eval: STOP_MODEL }, { wait: 300 }];
surfaces.forEach(([name, before, open, after, settled]) => {
  before.forEach((code) => { steps.push({ eval: code }, { wait: 500 }); });
  steps.push({ eval: SAMPLER }, { eval: `window.__scrollFlashStart(${JSON.stringify(open)})` }, { wait: 1500 });
  // 有「看完」的条件时接着逐帧量，等它成立（最多 8 秒）；到时还不成立，这一项算没跑完，不能当作没闪
  if (settled) {
    steps.push({ eval: `new Promise((resolve) => { const t0 = performance.now(); const check = () => ((${settled}) || performance.now() - t0 > 8000 ? resolve(1) : setTimeout(check, 50)); check(); })` });
    steps.push({ eval: `(${settled}) ? 1 : 0`, print: `settled|${name}` });
  }
  steps.push({ eval: 'window.__scrollFlashReport()', print: `flash|${name}` });
  after.forEach((code) => { steps.push({ eval: code }, { wait: 700 }); });
  steps.push({ eval: SHOW_BAR });
});

const plan = themes.map((theme) => {
  const item = { name: theme === 'dark' ? 'night' : 'day', url: '/test', injectCompact: true, theme, wait: 10000, steps };
  // 折叠组是按标题找的，标题是简体中文：有壳时把界面语言定住
  if (shellMode) Object.assign(item, { shell: true, url: '/test?lang=zh-CN', locale: 'zh-CN', localStorage: { i18nextLng: 'zh-CN' } });
  return item;
});

const work = fs.mkdtempSync(path.join(os.tmpdir(), 'neko-scroll-flash-'));
const planFile = path.join(work, 'plan.json');
fs.writeFileSync(planFile, JSON.stringify(plan));
const run = spawnSync(process.execPath, [path.join(__dirname, 'probe.cjs'), path.join(work, 'out'), planFile], { encoding: 'utf8', maxBuffer: 32 * 1024 * 1024 });
const output = (run.stdout || '') + (run.stderr || '');

let theme = '';
let seen = 0;
const failures = [];
const brokenSteps = [];
const thin = [];
output.split('\n').forEach((line) => {
  const head = line.match(/^== (\S+)/);
  if (head) { theme = head[1] === 'night' ? '夜间' : '日间'; return; }
  const text = line.trim();
  if (text.startsWith('step ') && text.includes(' failed: ')) { brokenSteps.push(`${theme} ${text.slice(0, 200)}`); return; }
  if (text.startsWith('FATAL shell: ')) { brokenSteps.push(`${theme} ${text.slice(0, 200)}`); return; }
  if (text.startsWith('settled|')) { if (!text.endsWith(': 1')) brokenSteps.push(`${theme} ${text.slice('settled|'.length, text.indexOf(': '))}：8 秒内没等到读完、换完`); return; }
  if (!text.startsWith('flash|')) return;
  const cut = text.indexOf(': ');
  const name = text.slice('flash|'.length, cut);
  seen += 1;
  let result;
  try { result = JSON.parse(text.slice(cut + 2)); } catch (_) { brokenSteps.push(`${theme} ${name}：结果读不出来`); return; }
  // 一秒半里少于 30 帧（每帧超过 50 毫秒）：页面卡，短的闪动可能漏掉，这次不算数
  if (result.frames < 30) thin.push(`${theme} ${name}（只量到 ${result.frames} 帧）`);
  result.flashes.forEach((item) => failures.push({ theme, name, item }));
});
fs.rmSync(work, { recursive: true, force: true });

const expected = surfaces.length * themes.length;
if (seen !== expected || brokenSteps.length) {
  console.log(`没跑完：应该看 ${expected} 个弹层，实际看了 ${seen} 个。`);
  brokenSteps.forEach((text) => console.log(`  ${text}`));
  if (!seen) console.log(output.split('\n').slice(-12).join('\n'));
  process.exit(2);
}
if (thin.length && !failures.length) {
  console.log(`量到的帧太少，这次不算数，重跑一次：${thin.join('、')}`);
  process.exit(2);
}
if (!failures.length) {
  console.log(`看了 ${seen} 个弹层的打开过程（${themes.map((t) => (t === 'dark' ? '夜间' : '日间')).join('、')}${shellMode ? '；有壳' : ''}），没有闪滚动条的。`);
  process.exit(0);
}
console.log(`打开的过程里闪了滚动条（${failures.length} 处）：`);
failures.forEach(({ theme: where, name, item }) => {
  const parts = [];
  if (item.flashY) parts.push(`竖向多出 ${item.flashY}px（停稳后多出 ${item.restY}px）`);
  if (item.flashX) parts.push(`横向多出 ${item.flashX}px（停稳后多出 ${item.restX}px）`);
  console.log(`  ${where} · ${name}：${item.name}，打开后 ${item.from} 到 ${item.to} 毫秒，${parts.join('，')}`);
});
console.log('修法见 static/css/neko-ui.css 里的 .nk-scroll-settle。');
process.exit(1);
