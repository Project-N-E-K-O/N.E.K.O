#!/usr/bin/env node
/**
 * 量贴纸摆正要挪多少：30 款贴纸原来是给卡片右上角画的，画面在格子里普遍偏右。
 * 单独摆在一块地方正中时（nk-sticker--stage）要按这里量出来的数挪回来。
 *
 *   node docs/design/ui-overhaul/tools/sticker-center.cjs           量一遍，写 sticker-centers.json；再跑 sticker-build.cjs 生成脚本
 *   node docs/design/ui-overhaul/tools/sticker-center.cjs --check   量现在摆出来正不正：哪一款偏出 1%（112px 宽时约 1px）就退出码 1
 *
 * 「正」的定义：只看主体（不算旁边的散星和圆点），墨迹重心和外框中心各占一半，落在格子正中。
 * 只看外框，半边轻半边重的（蛋糕、月牙）看着还是歪；只看重心，带把手、带尾巴的会被挤到一边。
 * 日夜两层是两幅画，各量各的。改了贴纸的画以后重跑。
 * Playwright 默认用 frontend/plugin-manager 里装的；工作区里没装时用环境变量 NEKO_PLAYWRIGHT 指到别处的 node_modules/playwright。
 */
'use strict';

const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..', '..', '..', '..');
const OUT = path.join(__dirname, 'sticker-centers.json');
const PLAYWRIGHT = process.env.NEKO_PLAYWRIGHT || path.join(ROOT, 'frontend', 'plugin-manager', 'node_modules', 'playwright');
const { chromium } = require(PLAYWRIGHT);
const W = 560, H = 480, LIMIT = 1;

// 页面里数像素：贴纸主体画到画布上，按不透明度算重心和外框
async function measure(page, id, theme) {
  const shot = await page.evaluate(([id, theme]) => {
    const root = document.documentElement;
    if (theme === 'night') root.setAttribute('data-theme', 'dark'); else root.removeAttribute('data-theme');
    const host = document.getElementById('host');
    host.replaceChildren(window.NekoStickers.create(id, { className: 'nk-sticker--stage' }));
    host.querySelectorAll('.nk-sticker__svg').forEach((svg) => {
      if (!svg.classList.contains('nk-sticker__' + theme)) { svg.remove(); return; }
      [...svg.children].forEach((node) => { if (node.tagName !== 'defs' && node.tagName !== 'g') node.remove(); });
    });
    return true;
  }, [id, theme]);
  if (!shot) throw new Error(id);
  const png = (await page.screenshot({ omitBackground: true })).toString('base64');
  return page.evaluate(async ([png, W, H]) => {
    const img = new Image(); img.src = 'data:image/png;base64,' + png; await img.decode();
    const c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
    const g = c.getContext('2d'); g.drawImage(img, 0, 0);
    const d = g.getImageData(0, 0, c.width, c.height).data;
    let s = 0, sx = 0, sy = 0, x0 = 1e9, y0 = 1e9, x1 = -1, y1 = -1;
    for (let y = 0; y < c.height; y += 1) for (let x = 0; x < c.width; x += 1) {
      const a = d[(y * c.width + x) * 4 + 3];
      if (a < 13) continue;
      s += a; sx += a * x; sy += a * y;
      x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y);
    }
    const mid = (w, b, o, size) => ((((w + b) / 2) - o) / size) * 100;
    return [mid(sx / s, (x0 + x1) / 2, c.width / 2, W), mid(sy / s, (y0 + y1) / 2, c.height / 2, H)];
  }, [png, W, H]);
}

(async () => {
  const check = process.argv.includes('--check');
  const browser = await chromium.launch(process.env.CI ? {} : { channel: 'chrome' });
  const result = {}; const bad = [];
  try {
    const page = await browser.newPage({ viewport: { width: W + 160, height: H + 160 }, deviceScaleFactor: 1 });
    await page.setContent('<!doctype html><body class="nk" style="margin:0"><div id="host" style="position:absolute;left:80px;top:80px;width:' + W + 'px;height:' + H + 'px"></div></body>');
    await page.addStyleTag({ content: fs.readFileSync(path.join(ROOT, 'static/css/neko-ui.css'), 'utf8')
      + 'html,body{background:transparent!important}.nk-sticker{display:block!important;--nk-sticker-w:' + W + 'px;--nk-sticker-rest:1}*{transition:none!important;animation:none!important}'
      + (check ? '' : '.nk-sticker__svg{translate:none!important}') });
    await page.addScriptTag({ content: fs.readFileSync(path.join(ROOT, 'static/neko-stickers.js'), 'utf8') });
    for (const id of await page.evaluate(() => window.NekoStickers.ids)) {
      const day = await measure(page, id, 'day'), night = await measure(page, id, 'night');
      if (check) {
        [['晴窗', day], ['星辉', night]].forEach(([name, v]) => { if (Math.max(Math.abs(v[0]), Math.abs(v[1])) > LIMIT) bad.push(id + ' ' + name + ' 偏 ' + v.map((n) => n.toFixed(1) + '%').join(' / ')); });
      } else {
        const back = (v) => v.map((n) => { const r = Math.round(-n * 10) / 10; return Object.is(r, -0) ? 0 : r; });
        result[id] = { day: back(day), night: back(night) };
      }
    }
  } finally { await browser.close(); }
  if (check) {
    if (bad.length) { console.error('贴纸摆在正中时偏了：\n' + bad.join('\n')); process.exit(1); }
    console.log('每一款摆在正中时都在 ' + LIMIT + '% 以内');
    return;
  }
  fs.writeFileSync(OUT, '{\n' + Object.keys(result).map((id) => '  ' + JSON.stringify(id) + ': ' + JSON.stringify(result[id])).join(',\n') + '\n}\n');
  console.log('写好了 ' + path.relative(ROOT, OUT));
})();
