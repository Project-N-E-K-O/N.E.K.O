// 悬停以后的字不能比平时更不显眼。
//
// 为什么要查：晴空玻璃把 --nk-primary-ink 换成了图标色，悬停规则拿它当字色，星辉里名字一悬停反而变暗
//（平时 #eeeafa，悬停 #c9c4ee）。看代码看不出来，只有在真页面上、在那块玻璃上量才知道。
//
// 怎么量：和 motion-audit.cjs 一样打开测试角色的首页（不建聊天连接、不改真实设置），逐个面板找出能点的东西，
// 真的把鼠标移上去。悬停前后颜色变了的字，各量一次它和身后底色的差别：
//   - 底色从截图里取（字先藏掉再拍同一块，取字框里像素的平均），字的颜色按它的透明度叠在这块底上；
//   - 「显不显眼」用 CIELAB 色差（亮度和鲜艳程度一起算）。不用对比度比大小：对比度只看亮度，
//     星辉里悬停变成金色的字亮度比平时近白的字低一点，对比度会小一点，可金色明明更显眼；
//   - 悬停后的色差比平时小 2 以上，或者平时够 4.5、悬停后对比度不到 4.5，就报出来，退出码 1；
//     悬停时身后垫了一层底的（按钮）显眼靠的是那层底，只查 4.5 的底线；
//   - 晴窗有两种已知例外，只打印数：点亮上的白字（规范 5.2），晴空玻璃以外的底上从正文深蓝换成主色的字（见下面的说明）。
// 只看字（自己带文字的元素），图标不看。
//
// 用法：node hover-ink.cjs [light|dark] [-v]     一次一两分钟；-v 把每一处量到的数都打出来
// 什么时候跑：改了悬停的颜色、改了玻璃或字的变量、新加了带悬停的行以后
const fs = require('fs');
const path = require('path');
const { chromium } = require(path.join(__dirname, '..', '..', '..', '..', 'frontend', 'plugin-manager', 'node_modules', 'playwright'));

const BASE = process.env.NEKO_UI_BASE || 'http://127.0.0.1:48911';
const args = process.argv.slice(2);
const theme = args.includes('dark') ? 'dark' : 'light';
const verbose = args.includes('-v');
const seedAll = JSON.parse(fs.readFileSync(path.join(__dirname, 'ls-seed.json'), 'utf8'));
const MOCK = (() => { try { return JSON.parse(fs.readFileSync(path.join(__dirname, 'plan-selfcheck.json'), 'utf8')).find((item) => item.mock).mock; } catch (_) { return {}; } })();
const P = 'live2d';
const DROP = 2;   // 色差小到人眼分不出的那一截不算

// 晴窗里悬停的字在哪块底上都是主色的字（--nk-hover-ink = --nk-primary-ink-base，#215f97，负责人 12-10 定的）。
// 冰晶和卡片上平时的名字是正文的深海军蓝（--nk-ink），比主色的字还深，悬停以后色差会小一截（对比度 11 左右变成 6 左右）：
// 这是定过的，记成已知例外，只打印数。只认这几样都对上的：晴窗；平时是晴空玻璃以外的底上的正文字色（所在底的 --nk-ink
// 就是 --nk-ink-ice：冰晶、卡片，还有没套玻璃的地方，它们的正文都是这一色；晴空玻璃把 --nk-ink 换成了 --nk-ink-sky，
// 不算）；悬停正好是 --nk-hover-ink，而且它就是定下来的
// 主色字 --nk-primary-ink-base，颜色也正是负责人看过实测定的 #215f97（以后谁把悬停色、或者主色字本身改成别的颜色，
// 这里不再放过，要重新看图再定）。只豁免「比平时更不显眼」这一条，4.5 的底线照常判
const BRAND_APPROVED = '#215f97';

// ── 颜色 ───────────────────────────────────────────────────
function decodePng(buf) {
  const zlib = require('zlib');
  let pos = 8; let width = 0; let height = 0; let colorType = 0; const idat = [];
  while (pos < buf.length) {
    const len = buf.readUInt32BE(pos); const type = buf.toString('ascii', pos + 4, pos + 8); const data = buf.subarray(pos + 8, pos + 8 + len);
    if (type === 'IHDR') { width = data.readUInt32BE(0); height = data.readUInt32BE(4); colorType = data[9]; } else if (type === 'IDAT') idat.push(data); else if (type === 'IEND') break;
    pos += 12 + len;
  }
  const bpp = colorType === 6 ? 4 : 3; const raw = zlib.inflateSync(Buffer.concat(idat)); const stride = width * bpp;
  const out = Buffer.alloc(width * height * 3); let prev = Buffer.alloc(stride);
  for (let y = 0; y < height; y += 1) {
    const f = raw[y * (stride + 1)]; const line = Buffer.from(raw.subarray(y * (stride + 1) + 1, (y + 1) * (stride + 1)));
    for (let x = 0; x < stride; x += 1) {
      const a = x >= bpp ? line[x - bpp] : 0; const b = prev[x]; const c = x >= bpp ? prev[x - bpp] : 0; let v = line[x];
      if (f === 1) v += a; else if (f === 2) v += b; else if (f === 3) v += (a + b) >> 1;
      else if (f === 4) { const p = a + b - c; const pa = Math.abs(p - a); const pb = Math.abs(p - b); const pc = Math.abs(p - c); v += pa <= pb && pa <= pc ? a : pb <= pc ? b : c; }
      line[x] = v & 255;
    }
    for (let x = 0; x < width; x += 1) { out[(y * width + x) * 3] = line[x * bpp]; out[(y * width + x) * 3 + 1] = line[x * bpp + 1]; out[(y * width + x) * 3 + 2] = line[x * bpp + 2]; }
    prev = line;
  }
  return { width, height, data: out };
}
function averageOf(buf) {
  const img = decodePng(buf); let r = 0; let g = 0; let b = 0; const n = img.width * img.height;
  for (let i = 0; i < n; i += 1) { r += img.data[i * 3]; g += img.data[i * 3 + 1]; b += img.data[i * 3 + 2]; }
  return [r / n, g / n, b / n];
}
const linear = (c) => { const v = c / 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
const luminance = (rgb) => 0.2126 * linear(rgb[0]) + 0.7152 * linear(rgb[1]) + 0.0722 * linear(rgb[2]);
const contrast = (a, b) => { const x = luminance(a); const y = luminance(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
function lab(rgb) {
  const [r, g, b] = rgb.map(linear);
  const t = (v) => (v > 0.008856 ? Math.cbrt(v) : 7.787 * v + 16 / 116);
  const X = t((r * 0.4124 + g * 0.3576 + b * 0.1805) / 0.95047); const Y = t(r * 0.2126 + g * 0.7152 + b * 0.0722); const Z = t((r * 0.0193 + g * 0.1192 + b * 0.9505) / 1.08883);
  return [116 * Y - 16, 500 * (X - Y), 200 * (Y - Z)];
}
const deltaE = (a, b) => { const p = lab(a); const q = lab(b); return Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]); };
// 算出来的颜色有两种写法：rgb()/rgba()（0–255），用了 color-mix() 的是 color(srgb …)（0–1）
function parseColor(text) {
  const s = String(text);
  const srgb = s.match(/color\(srgb\s+([^)]+)\)/);
  const m = srgb || s.match(/rgba?\(([^)]+)\)/);
  if (!m) return null;
  const parts = m[1].split(/[ ,/]+/).filter(Boolean).map(Number);
  if (parts.length < 3 || parts.some((v) => !Number.isFinite(v))) return null;
  return { rgb: parts.slice(0, 3).map((c) => (srgb ? c * 255 : c)), a: parts.length > 3 ? parts[3] : 1 };
}
const over = (fg, bg) => fg.rgb.map((c, i) => c * fg.a + bg[i] * (1 - fg.a));
const hex = (rgb) => '#' + rgb.map((c) => Math.round(c).toString(16).padStart(2, '0')).join('');

// ── 页面 ───────────────────────────────────────────────────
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
    if (req.method() !== 'GET' && url.pathname.startsWith('/api/')) return route.fulfill({ status: 200, contentType: 'application/json', body: '{"success":true}' });
    return route.continue();
  });
  page.on('pageerror', (e) => console.log('PAGEERROR ' + String(e).split('\n')[0].slice(0, 200)));
  await page.goto(BASE + '/test', { waitUntil: 'domcontentloaded', timeout: 30000 });
  await page.waitForTimeout(10000);
  // 动画关掉（只留过渡）：一直在闪的星、呼吸的玻璃会把底色量花
  await page.addStyleTag({ content: '*, *::before, *::after { animation: none !important; } canvas { visibility: hidden !important; }'
    + ' [data-hover-ink-hide], [data-hover-ink-hide] * { color: transparent !important; -webkit-text-fill-color: transparent !important; text-shadow: none !important; transition: none !important; }' });
  return { ctx, page };
}
const showBar = (page) => page.evaluate((p) => { const bar = document.getElementById(p + '-floating-buttons'); if (bar) bar.style.display = 'flex'; }, P);

// 范围里所有能点的东西（和 motion-audit.cjs 同一个找法），同一种只看第一个；每个记下它里面自己带字的元素
async function collect(page, label, rootSelector) {
  return page.evaluate(([sel, tag]) => {
    const root = document.querySelector(sel);
    if (!root) return [];
    const seen = new Set();
    const found = [];
    let serial = 0;
    [root].concat(Array.from(root.querySelectorAll('*'))).forEach((el) => {
      const cs = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      if (cs.display === 'none' || cs.visibility === 'hidden' || r.width < 6 || r.height < 6 || cs.pointerEvents === 'none') return;
      const name = el.tagName.toLowerCase();
      const control = name === 'button' || name === 'input' || name === 'a' || el.getAttribute('role') === 'button';
      const parentPointer = el.parentElement && getComputedStyle(el.parentElement).cursor === 'pointer';
      if (!control && !(cs.cursor === 'pointer' && !parentPointer)) return;
      if (el.disabled) return;
      const cls = (typeof el.className === 'string' ? el.className : '').split(/\s+/).filter(Boolean).slice(0, 3).join('.');
      const key = `${name}.${cls}`;
      if (seen.has(key)) return;
      seen.add(key);
      const id = `${tag}-${serial}`;
      serial += 1;
      let texts = 0;
      [el].concat(Array.from(el.querySelectorAll('*'))).forEach((node) => {
        const own = Array.from(node.childNodes).some((child) => child.nodeType === 3 && child.textContent.trim());
        const box = node.getBoundingClientRect();
        if (!own || box.width < 2 || box.height < 2 || getComputedStyle(node).visibility === 'hidden') return;
        // 能点的套着能点的（行里放一个按钮）：字归先记下它的外层，里面那个不改编号，不然外层按编号取不到
        if (node.hasAttribute('data-hover-ink-text')) return;
        node.setAttribute('data-hover-ink-text', `${id}-${texts}`);
        texts += 1;
      });
      if (texts) el.setAttribute('data-hover-ink-id', id);
      if (texts) found.push({ id, key, texts, text: (el.getAttribute('aria-label') || el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 14) });
    });
    return found;
  }, [rootSelector, label]);
}

const colors = (page, id) => page.evaluate((target) => Array.from(document.querySelectorAll(`[data-hover-ink-text^="${target}-"]`)).map((node) => getComputedStyle(node).color), id);

// 一处字：藏掉它拍它那一块，取平均当底色
async function background(page, textId) {
  const box = await page.evaluate((t) => {
    const node = document.querySelector(`[data-hover-ink-text="${t}"]`);
    const range = document.createRange(); range.selectNodeContents(node);
    const r = range.getBoundingClientRect();
    node.setAttribute('data-hover-ink-hide', '');
    return { x: r.left, y: r.top, width: r.width, height: r.height };
  }, textId);
  await page.waitForTimeout(40);
  const clip = { x: Math.max(0, Math.round(box.x)), y: Math.max(0, Math.round(box.y)), width: Math.max(1, Math.round(box.width)), height: Math.max(1, Math.round(box.height)) };
  const shot = await page.screenshot({ clip });
  await page.evaluate((t) => document.querySelector(`[data-hover-ink-text="${t}"]`).removeAttribute('data-hover-ink-hide'), textId);
  return averageOf(shot);
}

// 这处字所在那一块底上的几种字色：点亮渐变的两头、点亮上的字色、正文的字色（所在底的、冰晶上的）、悬停的字色、主色的字（按它自己那块底解析变量）。
// 变量没设时给一个认得出的占位色：探针放在字里面，不给的话会继承字自己的颜色，看着像对上了
const VAR_UNSET = 'rgb(1, 2, 3)';
const inkVars = (page, textId) => page.evaluate(([t, unset]) => {
  const node = document.querySelector(`[data-hover-ink-text="${t}"]`);
  const probe = document.createElement('i');
  probe.style.display = 'none';
  node.appendChild(probe);
  const read = (name) => { probe.style.color = `var(${name}, ${unset})`; return getComputedStyle(probe).color; };
  const out = {
    a: read('--nk-lit-a'), b: read('--nk-lit-b'), on: read('--nk-on-lit'),
    body: read('--nk-ink'), ice: read('--nk-ink-ice'), hover: read('--nk-hover-ink'), brand: read('--nk-primary-ink-base'),
  };
  probe.remove();
  return out;
}, [textId, VAR_UNSET]);
const sameColor = (x, y) => {
  const p = parseColor(x);
  const q = parseColor(y);
  return !!(p && q && hex(p.rgb) === hex(q.rgb) && Math.abs(p.a - q.a) < 0.01);
};
// 算出来的颜色（rgb() 写法）是不是这个不透明的 #rrggbb
const isHex = (colorText, want) => {
  const p = parseColor(colorText);
  return !!(p && p.a >= 0.99 && hex(p.rgb) === want.toLowerCase());
};
// 底色落在点亮渐变（a 到 b 那一条线）上：沿线取点，最近的一点色差在 12 以内
function onLitGradient(bg, lit) {
  const a = parseColor(lit.a);
  const b = parseColor(lit.b);
  if (!a || !b) return false;
  let best = Infinity;
  for (let i = 0; i <= 20; i += 1) {
    const t = i / 20;
    best = Math.min(best, deltaE(bg, a.rgb.map((c, k) => c + (b.rgb[k] - c) * t)));
  }
  return best <= 12;
}

function measure(colorText, bg) {
  const fg = parseColor(colorText);
  if (!fg) throw new Error(`认不出的字色写法：${colorText}（parseColor 只认 rgb()/rgba()/color(srgb …)）`);
  const ink = over(fg, bg);
  return { ink: hex(ink), bg: hex(bg), contrast: +contrast(ink, bg).toFixed(2), deltaE: +deltaE(ink, bg).toFixed(1) };
}

const results = [];
async function auditHover(page, label, rootSelector, restInside) {
  const targets = await collect(page, label, rootSelector);
  if (verbose) console.log(`  （${label}：${targets.length} 个能点的东西：${targets.map((t) => t.key + "「" + t.text + "」").join("、")}）`);
  const restPoint = async () => {
    if (!restInside) return [40, 40];
    const p = await page.evaluate((sel) => { const r = document.querySelector(sel); if (!r) return null; const b = r.getBoundingClientRect(); return [b.left + 40, b.top + 18]; }, rootSelector);
    return p || [40, 40];
  };
  for (const target of targets) {
    const box = await page.evaluate((id) => { const el = document.querySelector(`[data-hover-ink-id="${id}"]`); if (!el || !el.isConnected) return null; el.scrollIntoView({ block: 'nearest' }); const r = el.getBoundingClientRect(); return { x: r.left, y: r.top, w: r.width, h: r.height }; }, target.id);
    if (!box || box.w < 2) continue;
    const park = await restPoint();
    await page.mouse.move(park[0], park[1]);
    await page.waitForTimeout(600);
    const rest = await colors(page, target.id);
    await page.mouse.move(box.x + Math.min(box.w / 2, 60), box.y + box.h / 2, { steps: 3 });
    await page.waitForTimeout(600);
    const hover = await colors(page, target.id);
    const changed = rest.map((c, i) => (c !== hover[i] ? i : -1)).filter((i) => i >= 0);
    if (verbose && !changed.length) console.log(`    ${label} ${target.key}「${target.text}」悬停前后字色没变（${rest.join(' / ')}）`);
    for (const i of changed) {
      const textId = `${target.id}-${i}`;
      const hoverBg = await background(page, textId);
      await page.mouse.move(park[0], park[1]);
      await page.waitForTimeout(600);
      const restBg = await background(page, textId);
      const a = measure(rest[i], restBg);
      const b = measure(hover[i], hoverBg);
      const problems = [];
      // 悬停时身后垫了一层底（按钮、行内小按钮）：显眼靠的是那层底，字和底的差别变小是自然的，只守 4.5 的底线
      const backed = deltaE(restBg, hoverBg) > 3;
      if (!backed && b.deltaE < a.deltaE - DROP) problems.push('比平时更不显眼');
      if (a.contrast >= 4.5 && b.contrast < 4.5) problems.push('悬停后对比度不到 4.5');
      // 晴窗的两种已知例外，都只打印不算不及格：
      // lit   悬停时整颗点亮（蓝到粉的渐变上白字）：规范 5.2 登记过的，palette-check.cjs 也只打印。
      //       只认真的点亮：字是点亮上的字色，身后的底也确实在点亮渐变上；别处的白字照常判
      // brand 晴空玻璃以外的底上平时是正文深蓝、悬停换成定下来的主色字，只差在色差小了一截（见开头的说明）
      let known = '';
      if (problems.length && theme === 'light') {
        const inks = await inkVars(page, textId);
        const on = parseColor(inks.on);
        const restIsIceBody = sameColor(rest[i], inks.body) && sameColor(inks.body, inks.ice);
        const hoverIsBrand = sameColor(hover[i], inks.hover) && sameColor(inks.hover, inks.brand) && isHex(inks.brand, BRAND_APPROVED);
        if (on && hex(on.rgb) === b.ink && onLitGradient(hoverBg, inks)) known = 'lit';
        else if (problems.length === 1 && problems[0] === '比平时更不显眼' && restIsIceBody && hoverIsBrand) known = 'brand';
      }
      results.push({ where: label, key: target.key, text: target.text, rest: a, hover: b, problems, known });
      await page.mouse.move(box.x + Math.min(box.w / 2, 60), box.y + box.h / 2, { steps: 3 });
      await page.waitForTimeout(600);
    }
  }
  await page.mouse.move(40, 40);
}

(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true, args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--mute-audio'] });
  let ctx = null;
  let page = null;
  let fatal = '';
  try {
    ({ ctx, page } = await openPage(browser));
    const clickAt = async (sel) => { const r = await page.evaluate((s) => { const b = document.querySelector(s).getBoundingClientRect(); return [b.left + b.width / 2, b.top + b.height / 2]; }, sel); await page.mouse.move(r[0], r[1]); await page.mouse.down(); await page.mouse.up(); await page.mouse.move(250, 250); };
    await showBar(page); await clickAt(`#${P}-btn-settings`); await page.waitForTimeout(900);
    await auditHover(page, '快捷面板', `#${P}-popup-settings`);
    await clickAt(`#${P}-btn-settings`); await page.waitForTimeout(500);
    for (const section of ['chat', 'voice', 'avatar', 'privacy', 'character', 'appearance', 'social', 'advanced']) {
      await page.evaluate(([p, s]) => window.NekoAvatarMenu.openSettings(window.live2dManager, p, s), [P, section]); await page.waitForTimeout(700);
      await auditHover(page, `设置·${section}`, '#neko-settings-window .nk-set__pane');
    }
    await auditHover(page, '设置·导航', '#neko-settings-window .nk-set__nav');
    await page.evaluate(() => window.NekoAvatarMenu.closeSettings()); await page.waitForTimeout(500);
    await page.evaluate(() => window.nekoSocialHub.open()); await page.waitForTimeout(2800);
    await auditHover(page, '喵宇宙', '.neko-social-hub-panel', true);
    await page.evaluate(() => window.nekoSocialHub.close()); await page.waitForTimeout(500);
    await showBar(page); await clickAt(`.${P}-trigger-btn`); await page.waitForTimeout(1500);
    await auditHover(page, '语音面板', `#${P}-popup-mic`);
  } catch (e) {
    // 页面没打开（后端没起、地址不对）也算没跑完，和「有不及格」分开
    fatal = String(e).split('\n').slice(0, 2).join(' | ');
  } finally {
    if (ctx) await ctx.close().catch(() => {});
    await browser.close().catch(() => {});
  }

  const label = theme === 'dark' ? '夜间' : '日间';
  if (fatal) { console.log(`没跑完（${label}）：${fatal}`); process.exit(2); }
  if (!results.length) { console.log(`没量到任何悬停会变色的字（${label}），多半是页面没打开对。`); process.exit(2); }
  const line = (r) => `${r.where} ${r.key}「${r.text}」 平时 ${r.rest.ink} 对 ${r.rest.bg}：对比度 ${r.rest.contrast}、色差 ${r.rest.deltaE}；悬停 ${r.hover.ink} 对 ${r.hover.bg}：对比度 ${r.hover.contrast}、色差 ${r.hover.deltaE}`;
  const failed = results.filter((r) => r.problems.length && !r.known);
  const known = results.filter((r) => r.known);
  const KNOWN_NOTE = { lit: '晴窗点亮上的白字，规范 5.2', brand: '晴窗悬停换成主色的字，比平时的正文深蓝浅，12-10 定的' };
  if (verbose) results.forEach((r) => console.log(`  ${r.problems.length ? (r.known ? '已知例外' : '不及格') : '好'}  ${line(r)}`));
  known.forEach((r) => console.log(`  已知例外（${KNOWN_NOTE[r.known]}）  ${line(r)}`));
  if (!failed.length) {
    const notes = known.length ? `${known.length} 处是已知例外` : '';
    console.log(`量了 ${results.length} 处悬停会变色的字（${label}），没有悬停以后更不显眼的${notes ? `；${notes}` : ''}。`);
    process.exit(0);
  }
  console.log(`悬停以后更不显眼（${label}，${failed.length} 处）：`);
  failed.forEach((r) => console.log(`  ${r.problems.join('、')}  ${line(r)}`));
  console.log('悬停时变色的字用 --nk-hover-ink（static/css/neko-ui.css 主题变量那一节）。');
  process.exit(1);
})();
