// 细黑体看不清怎么办：同一个页面套几种补救办法，按 1:1 截同一块区域拼成长图，并量「实际渲染出来的对比度」。
// 实际对比度 = 截图里文字最深（夜间是最亮）的那批像素 和 背景像素 的亮度比。细笔画不到一个像素时，它会明显低于按色值算的名义对比度。
const fs = require('fs'); const path = require('path');
const { chromium } = require(require("path").join(__dirname, "..", "..", "..", "..", "frontend", "plugin-manager", "node_modules", "playwright"));
const OUT = __dirname;
const PAGE = require("url").pathToFileURL(require("path").join(__dirname, "..", "mockups", "api-settings.html")).href;
const slash = (p) => p.split(path.sep).join('/');
const COLOR = {   // 次要文字提一档：三级色用原来的二级色，二级色取二级和一级的中间值
  light: { '--nk-ink-2': '#374a71', '--nk-ink-3': '#4c6189' },
  dark: { '--nk-ink-2': '#e3e5fa', '--nk-ink-3': '#d2d6f5' },
};
const OPTS = [
  { key: 'now', name: '现状', note: '小字细体 300' },
  { key: 'color', name: '甲　只提颜色', note: '字重不动，次要文字的颜色提一档', color: true },
  { key: 'w350', name: '乙　小字加半档', note: '24px 以下的黑体 300 → 350，大字不动', weight: 350 },
  { key: 'w400', name: '丙　小字用常规', note: '24px 以下的黑体 300 → 400，大字不动', weight: 400 },
  { key: 'combo', name: '丁　常规 + 提颜色 + 收字距', note: '小字 400，次要颜色提一档，小字字距收到七成', weight: 400, color: true, track: 0.7 },
];
const SAMPLES = [['正在使用（18px 三级色）', '.plan span'], ['一切正常（22px 二级色）', '.state__ok span'], ['测一下（20px 按钮）', '.state .nk-btn']];

async function applyOpt(page, opt, theme) {
  await page.evaluate(({ opt, colors }) => {
    const root = document.documentElement;
    if (opt.color) for (const k of Object.keys(colors)) root.style.setProperty(k, colors[k]);
    if (!opt.weight && !opt.track) return;
    for (const el of document.querySelectorAll('.win *')) {
      if (![...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim())) continue;
      const cs = getComputedStyle(el);
      if (cs.fontFamily.indexOf('Noto Sans') !== 1 && cs.fontFamily.indexOf('Noto Sans') !== 0) continue;   // 只动界面正文字体，标题、她的话、数字不动
      if (parseFloat(cs.fontSize) >= 24) continue;
      const w = Number(cs.fontWeight), ls = parseFloat(cs.letterSpacing), ti = parseFloat(cs.textIndent);
      if (opt.weight && w <= 300) el.style.fontWeight = opt.weight;
      if (opt.track && ls > 0) { el.style.letterSpacing = (ls * opt.track) + 'px'; if (ti > 0) el.style.textIndent = (ti * opt.track) + 'px'; }
    }
  }, { opt, colors: COLOR[theme] });
}
async function contrast(page, tool, sel, theme) {
  const box = await page.evaluate((s) => { const rg = document.createRange(); rg.selectNodeContents(document.querySelector(s)); const r = rg.getBoundingClientRect(); return { x: r.x, y: r.y, width: r.width, height: r.height }; }, sel);   // 只量文字本身那一小块，不含按钮的边框和留白
  const buf = await page.screenshot({ clip: { x: Math.floor(box.x), y: Math.floor(box.y), width: Math.ceil(box.width), height: Math.ceil(box.height) } });
  return tool.evaluate(async ({ b64, dark }) => {
    const img = new Image(); img.src = 'data:image/png;base64,' + b64; await img.decode();
    const c = document.createElement('canvas'); c.width = img.width; c.height = img.height; const g = c.getContext('2d'); g.drawImage(img, 0, 0);
    const d = g.getImageData(0, 0, c.width, c.height).data; const L = [];
    const lin = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    for (let i = 0; i < d.length; i += 4) L.push(0.2126 * lin(d[i]) + 0.7152 * lin(d[i + 1]) + 0.0722 * lin(d[i + 2]));
    L.sort((a, b) => a - b);
    const bg = dark ? L[Math.floor(L.length * 0.2)] : L[Math.floor(L.length * 0.8)];        // 背景：占多数的那一端
    const ink = dark ? L[Math.floor(L.length * 0.97)] : L[Math.floor(L.length * 0.03)];   // 文字：最亮/最深的 3%，大致是笔画中心
    const hi = Math.max(bg, ink), lo = Math.min(bg, ink); return (hi + 0.05) / (lo + 0.05);
  }, { b64: buf.toString('base64'), dark: theme === 'dark' });
}
(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const table = {};
  for (const scale of [1, 0.75]) {   // 1 = 实际大小；0.75 = 应用预览面板里稿子被缩小后的大小
    const vw = Math.round(1600 * scale), vh = Math.round(900 * scale);
    const ctx = await browser.newContext({ viewport: { width: vw, height: vh }, deviceScaleFactor: 1 });
    const tool = await ctx.newPage(); await tool.goto('about:blank');
    for (const theme of ['light', 'dark']) {
      const rows = [];
      for (const opt of OPTS) {
        const page = await ctx.newPage();
        await page.goto(PAGE + '?theme=' + theme + '&state=free&clean=1'); await page.evaluate(() => document.fonts.ready); await page.waitForTimeout(900);
        await applyOpt(page, opt, theme); await page.waitForTimeout(300);
        const nums = []; for (const [label, sel] of SAMPLES) nums.push([label, await contrast(page, tool, sel, theme)]);
        table[scale + '|' + theme + '|' + opt.key] = nums;
        if (scale === 1) {
          const clip = await page.evaluate(() => { const a = document.querySelector('.state').getBoundingClientRect(), b = document.querySelector('.plans').getBoundingClientRect(); return { x: a.left - 14, y: a.top - 14, width: a.width + 28, height: b.bottom - a.top + 30 }; });
          const shot = path.join(OUT, `_${theme}-${opt.key}.png`); await page.screenshot({ path: shot, clip }); rows.push({ opt, shot, nums, w: Math.round(clip.width) });
        }
        await page.close();
      }
      if (scale === 1) {
        const ink = theme === 'dark' ? '#eef0ff' : '#243056', ink2 = theme === 'dark' ? '#b9bfe8' : '#5a6690', bg = theme === 'dark' ? '#1f2350' : '#dbe7ff';
        const html = `<html><body style="margin:0;padding:22px 24px 26px;background:${bg};font-family:'Noto Sans SC','Microsoft YaHei UI',sans-serif;color:${ink}">
          <div style="font-size:24px;font-weight:500;letter-spacing:.12em;margin:0 4px 4px">${theme === 'dark' ? '夜间' : '日间'} · 细黑体看不清的几种补救（原始大小，没有缩放）</div>
          <div style="font-size:15px;color:${ink2};letter-spacing:.06em;margin:0 4px 16px">每行右侧的数字是「正在使用」这行小字实际渲染出来的对比度，越大越清楚；4.5 是通常的及格线。</div>
          ${rows.map((r) => `<div style="display:flex;align-items:baseline;gap:14px;margin:14px 4px 8px"><span style="font-size:21px;font-weight:500;letter-spacing:.08em">${r.opt.name}</span><span style="font-size:15px;color:${ink2}">${r.opt.note}</span><span style="margin-left:auto;font-size:19px;font-weight:500">${r.nums[0][1].toFixed(1)} : 1</span></div><img src="file:///${slash(r.shot)}" style="display:block;width:${r.w}px;border-radius:14px">`).join('')}
          </body></html>`;
        const tmp = path.join(OUT, '_sheet.html'); fs.writeFileSync(tmp, html);
        const sp = await ctx.newPage(); await sp.setViewportSize({ width: rows[0].w + 48, height: 600 }); await sp.goto('file:///' + slash(tmp)); await sp.waitForTimeout(500);
        await sp.screenshot({ path: path.join(OUT, `thin-fix-${theme === 'dark' ? 'night' : 'day'}.png`), fullPage: true }); await sp.close();
      }
    }
    await ctx.close();
  }
  for (const k of Object.keys(table)) console.log(k.padEnd(18), table[k].map((n) => n[0].split('（')[0] + ' ' + n[1].toFixed(2)).join(' | '));
  fs.writeFileSync(path.join(OUT, 'contrast.json'), JSON.stringify(table, null, 1));
  await browser.close();
  for (const f of fs.readdirSync(OUT)) if (f.startsWith('_')) fs.unlinkSync(path.join(OUT, f));
})();
