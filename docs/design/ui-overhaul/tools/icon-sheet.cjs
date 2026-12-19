// 图标登记表（static/avatar/avatar-ui-icons.js，window.NekoIcons）的样张和居中检查。
//
// 用法：
//   node icon-sheet.cjs                          全部图标出一张样张，写到系统临时目录（路径打印出来）
//   node icon-sheet.cjs <输出.png>               写到指定位置；量到的数另存一份 <输出>.json
//   node icon-sheet.cjs <输出.png> mic,cat,x     只看点名的几个（不给输出路径时第一个参数也可以直接是名字）
//   node icon-sheet.cjs --check                  只量不出图：打印超标的，有超标退出码 1
//   node icon-sheet.cjs --check mic,cat          只量点名的几个
// 退出码：0 正常（--check 时是「都合格」）；1 --check 有超标；2 没跑完（名字不认识、页面报错、样式库的停用写法对不上）。
//
// 什么时候跑：登记表里改了、加了图标（细线层 PATHS 或剪纸层 CUTS），提交前跑一遍 --check，再出样张看一眼。
//
// 样张：左半晴窗、右半星辉，每个图标一格：
//   - 放大的图：这一主题下用户看到的那一层（晴窗里入口图标显剪纸，别的显细线）。红十字是格心，红虚线是安全区，
//     绿框是量到的墨迹外接框（超标时变红）。剪纸层的绿框是按下面「量剪纸层」的办法量的，和平时的样子差半步叠影，不是画错。
//   - 名字、量到的偏差（格）：外接框中心离格心多远，先横后竖，正数是往右、往下。
//   - 入口图标（有剪纸层的）再按实际大小放进她身边的圆钮（.nk-orb）里，依次是平时、亮起、停用。
//
// 怎么量：
//   不起后端。开一个空白页，把样式库（neko-ui.css、neko-avatar-menu.css）和登记表脚本原样内联进去，
//   用 NekoIcons.create(名字) 和 NekoIcons.create(名字, { entry: true }) 出图，所以量到的、看到的就是产品里的样子。
//   每个图标单独按 10 倍画在透明底上（240px 见方，四周留 4 格的空，画出格子外的也量得到），
//   截一张图，取透明度超过一成的像素，它们的外接框就是墨迹。
//   - 细线层：create(名字)，颜色、线宽都是样式库给的。
//   - 剪纸层：create(名字, { entry: true })，放在晴窗里、套一层停用的祖先（[aria-disabled="true"]）。
//     平时剪纸层是「主体往左上挪半步、叠影往右下挪半步」，合起来才居中；只量主体会偏左上，连叠影一起量又会偏右下。
//     停用时样式库把叠影藏掉、主体挪回正中，正好只剩「主体加点睛」，量的就是它。
//     量之前用 getComputedStyle 确认叠影确实藏了、主体确实没挪、细线层确实没露出来；对不上就退出码 2，
//     说明样式库里停用的写法改了，要跟着改这里的 DISABLED_ATTR。
//
// 规矩（各层各量各的）：
//   1. 外接框中心离格心 (12,12) 横竖都不超过 0.5 格。
//   2. 墨迹在安全区 2.5 到 21.5 以内（留 0.05 格的余量：10 倍下是半个像素，抗锯齿的边会多出来这么一点）。
//   有意不居中的写在下面 OFF_CENTER_OK 里，带理由；只免第 1 条，第 2 条照查。
const fs = require('fs');
const os = require('os');
const path = require('path');
const { chromium } = require(path.join(__dirname, '..', '..', '..', '..', 'frontend', 'plugin-manager', 'node_modules', 'playwright'));

const ROOT = path.resolve(__dirname, '..', '..', '..', '..');
// 量另一份登记表（试改的副本）时用这个环境变量指过去；平时不用
const REGISTRY = process.env.NEKO_ICON_REGISTRY
  ? path.resolve(process.env.NEKO_ICON_REGISTRY)
  : path.join(ROOT, 'static', 'avatar', 'avatar-ui-icons.js');
const CSS_FILES = [
  path.join(ROOT, 'static', 'css', 'neko-ui.css'),
  path.join(ROOT, 'static', 'css', 'neko-avatar-menu.css'),   // 圆钮（.nk-orb）的样子在这一份里
];

// 有意不居中的图标：名字 → 理由。只免「中心离格心不超过 0.5 格」那一条
const OFF_CENTER_OK = {
  resize: '窗口角上的拖柄，贴着右下角画',
  'volume-low': '和 volume 是同一个喇叭，切换时不能左右跳',
  'win-min': '横线落在 16px 的整像素上，比格心低 0.75 格',
};

const MAX_OFF = 0.5;             // 中心最多偏多少格
const SAFE_LO = 2.5;             // 安全区
const SAFE_HI = 21.5;
const SAFE_EPS = 0.05;           // 安全区的余量
const ALPHA_MIN = 25;            // 透明度超过一成（255 的一成）才算墨迹
const SCALE = 10;                // 量的时候放大几倍
const PAD = 4;                   // 量的时候格子四周留几格
const CELL = (24 + PAD * 2) * SCALE;
const COLS = 16;                 // 量的时候一排放几个
const BAND_ROWS = 4;             // 一次截几排
// 停用的写法：样式库里认祖先的 :disabled 或 [aria-disabled="true"]（neko-ui.css「入口图标」一节）
const DISABLED_ATTR = 'aria-disabled="true"';

// 没跑完：抛出去，由最外面关掉浏览器、以退出码 2 结束
function fail(msg) {
  throw Object.assign(new Error(msg), { plain: true });
}

// 登记表里的名字：PATHS 每行「名字: '<…'」，登记表文件头说了这个写法有别处依赖、不会改
function registryNames(src) {
  const out = [];
  for (const m of src.matchAll(/^\s*'?([a-z0-9-]+)'?: '</gm)) out.push(m[1]);
  return out;
}

function parseArgs(argv) {
  const opt = { check: false, out: '', pick: null };
  for (const a of argv) {
    if (a === '--check') opt.check = true;
    else if (a.startsWith('--')) fail(`不认识的开关：${a}（用法见文件头）`);
    else if (/\.png$/i.test(a)) opt.out = a;
    else if (!opt.pick) opt.pick = a.split(',').map((s) => s.trim()).filter(Boolean);
    else fail(`多出来的参数：${a}（用法见文件头）`);
  }
  return opt;
}

// 内联进页面：样式里不能有 </style>，脚本里的 </ 换成 <\/（在 JS 字符串里两者一样）
function pageHead(cssTexts, extraCss) {
  for (const t of cssTexts) if (/<\/style/i.test(t)) fail('样式表里有 </style>，没法内联');
  return `<meta charset="utf-8">${cssTexts.map((t) => `<style>${t}</style>`).join('')}<style>${extraCss}</style>`;
}
const inlineScript = (js) => `<script>${js.replace(/<\//g, '<\\/')}</script>`;

// ---- 量 ----
const MEASURE_CSS = `
html, body { margin: 0; background: transparent !important; }
.m-cell { position: absolute; width: ${CELL}px; height: ${CELL}px; background: transparent !important; color: #000; }
.m-cell > svg { position: absolute; left: ${PAD * SCALE}px; top: ${PAD * SCALE}px; width: ${24 * SCALE}px; height: ${24 * SCALE}px; overflow: visible; color: #000; }
`;

async function measure(page, jobs, cssTexts, registrySrc) {
  const rows = Math.ceil(jobs.length / COLS);
  await page.setViewportSize({ width: COLS * CELL, height: 800 });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.setContent(`<!doctype html><html><head>${pageHead(cssTexts, MEASURE_CSS)}</head><body>${inlineScript(registrySrc)}<div id="m" style="position:relative;width:${COLS * CELL}px;height:${rows * CELL}px"></div></body></html>`);
  // 摆格子，顺便确认剪纸层确实是「停用」的样子
  const problems = await page.evaluate(({ jobs, COLS, CELL, DISABLED_ATTR }) => {
    const host = document.getElementById('m');
    const bad = [];
    jobs.forEach((j, i) => {
      const cell = document.createElement('div');
      cell.className = 'm-cell';
      cell.style.left = (i % COLS) * CELL + 'px';
      cell.style.top = Math.floor(i / COLS) * CELL + 'px';
      if (j.layer === 'cut') {
        cell.setAttribute('data-theme', 'light');
        const [k, v] = DISABLED_ATTR.split('=');
        cell.setAttribute(k, v.replace(/"/g, ''));
        cell.appendChild(window.NekoIcons.create(j.name, { entry: true }));
      } else {
        cell.setAttribute('data-theme', 'dark');
        cell.appendChild(window.NekoIcons.create(j.name));
      }
      host.appendChild(cell);
    });
    const isIdentity = (t) => t === 'none' || /^matrix\(1, 0, 0, 1, -?0, -?0\)$/.test(t);
    host.querySelectorAll('.m-cell').forEach((cell, i) => {
      const j = jobs[i];
      if (j.layer !== 'cut') return;
      const svg = cell.firstElementChild;
      const line = svg.querySelector('.nk-i-line');
      const cut = svg.querySelector('.nk-i-cut');
      const under = svg.querySelector('.nk-i-under');
      if (!cut) { bad.push(`${j.name}：create(名字, { entry: true }) 没出剪纸层`); return; }
      if (line && getComputedStyle(line).opacity !== '0') bad.push(`${j.name}：晴窗里细线层没藏（opacity ${getComputedStyle(line).opacity}）`);
      if (getComputedStyle(cut).opacity !== '1') bad.push(`${j.name}：晴窗里剪纸层没显（opacity ${getComputedStyle(cut).opacity}）`);
      if (!isIdentity(getComputedStyle(cut).transform)) bad.push(`${j.name}：停用时主体没挪回正中（transform ${getComputedStyle(cut).transform}）`);
      if (under && getComputedStyle(under).opacity !== '0') bad.push(`${j.name}：停用时叠影没藏（opacity ${getComputedStyle(under).opacity}）`);
    });
    return bad;
  }, { jobs, COLS, CELL, DISABLED_ATTR });
  if (problems.length) {
    fail(`停用状态对不上，量不准（样式库里停用的写法可能改了，见文件头「量剪纸层」）：\n  ${problems.slice(0, 8).join('\n  ')}`);
  }
  await page.evaluate(() => document.fonts.ready);

  const out = {};
  for (let r0 = 0; r0 < rows; r0 += BAND_ROWS) {
    const nRows = Math.min(BAND_ROWS, rows - r0);
    const shot = await page.screenshot({
      fullPage: true, omitBackground: true, type: 'png',
      clip: { x: 0, y: r0 * CELL, width: COLS * CELL, height: nRows * CELL },
    });
    const part = await page.evaluate(async ({ b64, r0, nRows, jobs, COLS, CELL, SCALE, PAD, ALPHA_MIN }) => {
      const img = new Image();
      img.src = 'data:image/png;base64,' + b64;
      await img.decode();
      const c = document.createElement('canvas');
      c.width = img.width; c.height = img.height;
      const ctx = c.getContext('2d', { willReadFrequently: true });
      ctx.drawImage(img, 0, 0);
      const res = {};
      const r2 = (v) => Math.round(v * 100) / 100;
      for (let rr = 0; rr < nRows; rr++) for (let cc = 0; cc < COLS; cc++) {
        const i = (r0 + rr) * COLS + cc;
        if (i >= jobs.length) break;
        const d = ctx.getImageData(cc * CELL, rr * CELL, CELL, CELL).data;
        let x0 = CELL, y0 = CELL, x1 = -1, y1 = -1;
        for (let y = 0; y < CELL; y++) for (let x = 0; x < CELL; x++) {
          if (d[(y * CELL + x) * 4 + 3] > ALPHA_MIN) {
            if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y;
          }
        }
        const key = jobs[i].name + '|' + jobs[i].layer;
        if (x1 < 0) { res[key] = { empty: true }; continue; }
        // 像素换成格：减去四周留的空，除以放大倍数；右、下边取像素的外沿
        const bx0 = x0 / SCALE - PAD, by0 = y0 / SCALE - PAD, bx1 = (x1 + 1) / SCALE - PAD, by1 = (y1 + 1) / SCALE - PAD;
        res[key] = { x0: r2(bx0), y0: r2(by0), x1: r2(bx1), y1: r2(by1), dx: r2((bx0 + bx1) / 2 - 12), dy: r2((by0 + by1) / 2 - 12) };
      }
      return res;
    }, { b64: shot.toString('base64'), r0, nRows, jobs, COLS, CELL, SCALE, PAD, ALPHA_MIN });
    Object.assign(out, part);
  }
  return out;
}

// 按规矩判一层：返回 { off, outside, empty, exempt }
function judge(name, m) {
  if (!m || m.empty) return { empty: true };
  const offBy = Math.abs(m.dx) > MAX_OFF || Math.abs(m.dy) > MAX_OFF;
  const exempt = offBy && Object.prototype.hasOwnProperty.call(OFF_CENTER_OK, name);
  return {
    off: offBy && !exempt,
    exempt,
    outside: m.x0 < SAFE_LO - SAFE_EPS || m.y0 < SAFE_LO - SAFE_EPS || m.x1 > SAFE_HI + SAFE_EPS || m.y1 > SAFE_HI + SAFE_EPS,
  };
}

// ---- 样张 ----
const SHEET_CSS = `
*, *::before, *::after { box-sizing: border-box; }
html, body { margin: 0; }
body { font: 12px/1.4 var(--nk-font, system-ui, sans-serif); width: 2400px; }
.s-wrap { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
.s-pane { padding: 16px 18px 22px; background: var(--nk-bg-grad), var(--nk-bg); color: var(--nk-ink); }
.s-pane h2 { margin: 0 0 4px; font-size: 16px; font-weight: 600; }
.s-pane p { margin: 0 0 12px; font-size: 11.5px; color: var(--nk-ink-2); }
.s-grid { display: grid; gap: 10px; grid-template-columns: repeat(auto-fill, minmax(176px, 1fr)); }
.s-cell { display: flex; flex-direction: column; align-items: center; gap: 3px; padding: 8px 4px 8px; border-radius: 12px; background: var(--nk-surface-1); border: 1px solid var(--nk-line); }
.s-zoom { position: relative; display: grid; place-items: center; width: 104px; height: 104px; }
.s-zoom > svg.nk-icon { width: 96px; height: 96px; }
.s-zoom > svg.nk-icon:not(.nk-icon--entry) { color: var(--nk-icon); }
.s-guide { position: absolute; left: 4px; top: 4px; width: 96px; height: 96px; overflow: visible; fill: none; pointer-events: none; }
.s-guide .cross { stroke: #ff3b6b; stroke-width: .12; opacity: .55; }
.s-guide .safe { stroke: #ff3b6b; stroke-width: .1; stroke-dasharray: .6 .6; opacity: .45; }
.s-guide .bbox { stroke: #19a974; stroke-width: .14; }
.s-zoom.bad .s-guide .bbox { stroke: #ff3b6b; stroke-width: .24; }
.s-name { font-size: 12.5px; }
.s-name small { font-size: 10.5px; color: var(--nk-ink-2); margin-left: 4px; }
.s-num { font: 10.5px/1.3 Consolas, monospace; color: var(--nk-ink-2); white-space: nowrap; }
.s-num.bad { color: #e0284f; font-weight: 700; }
.s-num.ok-list { color: #c77700; }
[data-theme="dark"] .s-num.bad { color: #ff7d95; }
[data-theme="dark"] .s-num.ok-list { color: #ffc46b; }
.s-orbs { display: flex; gap: 8px; margin-top: 4px; transition: none; }
.s-orbs .nk-orb { flex: none; padding: 0; cursor: default; }
`;

async function renderSheet(page, names, cuts, meas, cssTexts, registrySrc, outPng) {
  const width = 2400;
  await page.setViewportSize({ width, height: 900 });
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await page.setContent(`<!doctype html><html data-theme="light"><head>${pageHead(cssTexts, SHEET_CSS)}</head><body>${inlineScript(registrySrc)}<div class="s-wrap" id="s"></div></body></html>`);
  const verdicts = {};
  for (const n of names) {
    verdicts[n] = { line: judge(n, meas[n + '|line']) };
    if (cuts.includes(n)) verdicts[n].cut = judge(n, meas[n + '|cut']);
  }
  await page.evaluate(({ names, cuts, meas, verdicts, OFF_CENTER_OK }) => {
    const host = document.getElementById('s');
    const sg = (v) => (v > 0 ? '+' : '') + v.toFixed(2);
    const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
    const SVG = 'http://www.w3.org/2000/svg';
    function guide(m) {
      const g = document.createElementNS(SVG, 'svg');
      g.setAttribute('class', 's-guide'); g.setAttribute('viewBox', '0 0 24 24');
      g.innerHTML = '<rect class="safe" x="2.5" y="2.5" width="19" height="19"/><path class="cross" d="M12 0v24M0 12h24"/>' +
        (m && !m.empty ? `<rect class="bbox" x="${m.x0}" y="${m.y0}" width="${m.x1 - m.x0}" height="${m.y1 - m.y0}"/>` : '');
      return g;
    }
    function numLine(label, m, v) {
      if (!m || m.empty) return el('div', 's-num bad', `${label} 空的`);
      const tag = v.exempt ? '（白名单）' : v.outside ? '（出安全区）' : '';
      return el('div', 's-num' + (v.off || v.outside ? ' bad' : v.exempt ? ' ok-list' : ''), `${label} ${sg(m.dx)}, ${sg(m.dy)}${tag}`);
    }
    function orb(name, state) {
      const b = el('button', 'nk-orb');
      b.type = 'button';
      if (state === 'lit') b.setAttribute('data-active', 'true');
      if (state === 'off') b.disabled = true;
      b.appendChild(el('span', 'nk-orb__face'));
      const icons = el('span', 'nk-orb__icons');
      icons.appendChild(window.NekoIcons.create(name, { entry: true, className: 'nk-orb__icon' }));
      b.appendChild(icons);
      return b;
    }
    for (const theme of ['light', 'dark']) {
      const pane = el('section', 's-pane');
      pane.setAttribute('data-theme', theme);
      pane.appendChild(el('h2', '', `${theme === 'light' ? '晴窗' : '星辉'} · 图标登记表（${names.length} 个，入口图标 ${names.filter((n) => cuts.includes(n)).length} 个）`));
      pane.appendChild(el('p', '', theme === 'light'
        ? '放大图是这个主题下显出来的那一层：入口图标是剪纸（绿框按停用时的主体加点睛量），别的是细线。红十字是格心，红虚线是安全区 2.5–21.5。圆钮依次是平时、亮起、停用。'
        : '星辉里所有图标都显细线。偏差是外接框中心离格心多少格，先横后竖；超过 0.5 格或出安全区标红，白名单里的标黄。'));
      const grid = el('div', 's-grid');
      for (const name of names) {
        const entry = cuts.includes(name);
        const layer = theme === 'light' && entry ? 'cut' : 'line';
        const m = meas[name + '|' + layer];
        const v = verdicts[name][layer];
        const cell = el('div', 's-cell');
        const zoom = el('div', 's-zoom' + (v.off || v.outside || v.empty ? ' bad' : ''));
        zoom.appendChild(window.NekoIcons.create(name, { entry }));
        zoom.appendChild(guide(m));
        cell.appendChild(zoom);
        const nm = el('div', 's-name', name);
        nm.appendChild(el('small', '', entry ? '入口' : '小'));
        cell.appendChild(nm);
        cell.appendChild(numLine(layer === 'cut' ? '剪纸' : '细线', m, v));
        if (OFF_CENTER_OK[name]) cell.title = OFF_CENTER_OK[name];
        if (entry) {
          const orbs = el('div', 'nk-orbs-host s-orbs');
          for (const st of ['rest', 'lit', 'off']) orbs.appendChild(orb(name, st));
          cell.appendChild(orbs);
        }
        grid.appendChild(cell);
      }
      pane.appendChild(grid);
      host.appendChild(pane);
    }
  }, { names, cuts, meas, verdicts, OFF_CENTER_OK });
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(1500);   // 等「亮起」的那一下动画播完
  fs.mkdirSync(path.dirname(path.resolve(outPng)), { recursive: true });
  await page.screenshot({ path: outPng, fullPage: true });
}

(async () => {
  const opt = parseArgs(process.argv.slice(2));
  if (!fs.existsSync(REGISTRY)) fail(`找不到登记表：${REGISTRY}`);
  const registrySrc = fs.readFileSync(REGISTRY, 'utf8');
  const cssTexts = CSS_FILES.map((f) => fs.readFileSync(f, 'utf8'));
  const all = registryNames(registrySrc);
  if (!all.length) fail('登记表里一个名字也没读到（PATHS 的写法变了？）');
  let names = all;
  if (opt.pick) {
    const unknown = opt.pick.filter((n) => !all.includes(n));
    if (unknown.length) fail(`登记表里没有：${unknown.join(', ')}`);
    names = opt.pick;
  }

  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const errs = [];
  let code = 0;
  try {
    const page = await browser.newPage({ deviceScaleFactor: 1 });
    page.on('pageerror', (e) => errs.push(String(e)));
    // 先在页面里问登记表：哪些名字认得、哪些有剪纸层（以接口为准，不另外解析 CUTS）
    await page.setContent(`<!doctype html><html><head><meta charset="utf-8"></head><body>${inlineScript(registrySrc)}</body></html>`);
    const info = await page.evaluate((names) => {
      const N = window.NekoIcons;
      if (!N) return null;
      return { missing: names.filter((n) => !N.has(n)), cuts: names.filter((n) => N.hasCut(n)) };
    }, names);
    if (!info) fail(`登记表脚本没跑起来：${errs.join(' | ') || '没有 window.NekoIcons'}`);
    if (info.missing.length) fail(`读到了名字但 NekoIcons.has 不认：${info.missing.join(', ')}`);
    const cuts = info.cuts;

    const jobs = [];
    for (const n of names) {
      jobs.push({ name: n, layer: 'line' });
      if (cuts.includes(n)) jobs.push({ name: n, layer: 'cut' });
    }
    const t0 = Date.now();
    const meas = await measure(page, jobs, cssTexts, registrySrc);

    // 报告
    const issues = [];
    const exempted = [];
    for (const j of jobs) {
      const m = meas[j.name + '|' + j.layer];
      const v = judge(j.name, m);
      const label = `${j.name}（${j.layer === 'cut' ? '剪纸' : '细线'}）`;
      if (v.empty) { issues.push(`  空的   ${label}`); continue; }
      if (v.off) issues.push(`  偏     ${label}  横 ${m.dx}  竖 ${m.dy}`);
      if (v.outside) issues.push(`  出界   ${label}  ${m.x0}–${m.x1} × ${m.y0}–${m.y1}`);
      if (v.exempt) exempted.push(`  白名单 ${label}  横 ${m.dx}  竖 ${m.dy}：${OFF_CENTER_OK[j.name]}`);
    }
    console.log(`量了 ${names.length} 个图标（入口图标 ${cuts.length} 个），共 ${jobs.length} 层，用时 ${((Date.now() - t0) / 1000).toFixed(1)} 秒；超标 ${issues.length} 处`);
    for (const s of issues) console.log(s);
    if (exempted.length) { console.log('有意不居中的（不算超标）：'); for (const s of exempted) console.log(s); }
    if (process.env.NEKO_ICON_REGISTRY) console.log(`（量的是 ${REGISTRY}）`);

    if (opt.check) {
      code = issues.length ? 1 : 0;
    } else {
      const outPng = path.resolve(opt.out || path.join(os.tmpdir(), 'neko-icon-sheet.png'));
      await renderSheet(page, names, cuts, meas, cssTexts, registrySrc, outPng);
      const outJson = outPng.replace(/\.png$/i, '') + '.json';
      const data = {};
      for (const n of names) {
        data[n] = { entry: cuts.includes(n), line: meas[n + '|line'] };
        if (cuts.includes(n)) data[n].cut = meas[n + '|cut'];
      }
      fs.writeFileSync(outJson, JSON.stringify(data, null, 1));
      console.log(`样张：${outPng}`);
      console.log(`量到的数：${outJson}`);
    }
    if (errs.length) { console.log('页面报错：' + errs.slice(0, 3).join(' | ')); code = 2; }
  } finally {
    await browser.close();
  }
  process.exit(code);
})().catch((e) => { console.error(e && e.plain ? e.message : e); process.exit(2); });
