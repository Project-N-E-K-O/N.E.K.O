// Capture transparent cutouts of the avatar (UI hidden) for use in mockups.
// Usage: node cutout.cjs <outDir>
const path = require('path');
const fs = require('fs');
const { chromium } = require(require("path").join(__dirname, "..", "..", "..", "..", "frontend", "plugin-manager", "node_modules", "playwright"));
const BASE = 'http://127.0.0.1:48911';
const outDir = process.argv[2];
const seed = JSON.parse(fs.readFileSync(path.join(__dirname, 'ls-seed.json'), 'utf8'));

const JOBS = [
    { name: 'avatar-chibi', url: '/web_chat_compact', wait: 10000, viewport: [1200, 900] },
];

(async () => {
  fs.mkdirSync(outDir, { recursive: true });
  const browser = await chromium.launch({ channel: 'chrome', headless: true, args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--mute-audio'] });
  for (const job of JOBS) {
    const ctx = await browser.newContext({ viewport: { width: job.viewport[0], height: job.viewport[1] }, locale: 'zh-CN', colorScheme: 'light', deviceScaleFactor: 1 });
    await ctx.addInitScript((seedObj) => {
      try { for (const [k, v] of Object.entries(seedObj)) localStorage.setItem(k, v); localStorage.setItem('neko-dark-mode', 'false'); } catch (_) {}
    }, seed);
    const page = await ctx.newPage();
    await page.goto(BASE + job.url, { waitUntil: 'domcontentloaded', timeout: 30000 });
    await page.waitForTimeout(job.wait);
    const info = await page.evaluate(() => {
      const keep = (el) => el.tagName === 'CANVAS' || el.querySelector && el.querySelector('canvas') || /pngtuber/i.test(el.id || '') && /container|stage|root|layer/i.test(el.id || '');
      const hidden = [];
      for (const el of Array.from(document.body.children)) {
        if (el.tagName === 'SCRIPT' || el.tagName === 'STYLE' || el.tagName === 'LINK') continue;
        if (!keep(el)) { el.style.setProperty('visibility', 'hidden', 'important'); hidden.push((el.id || el.className || el.tagName).toString().slice(0, 40)); }
      }
      // hide floating buttons / lock icons / popups that live inside kept containers
      document.querySelectorAll('[id$="floating-buttons"], [id*="lock-icon"], [id*="-popup-"], [class*="floating-btn"], [id*="return"], [class*="reaction-bubble"], img[src*="locked_icon"], img[src*="unlocked_icon"]').forEach((el) => el.style.setProperty('visibility', 'hidden', 'important'));
      return { hidden: hidden.length, kept: Array.from(document.body.children).filter((el) => el.style.visibility !== 'hidden' && !['SCRIPT', 'STYLE', 'LINK'].includes(el.tagName)).map((el) => (el.id || el.tagName)) };
    });
    await page.waitForTimeout(600);
    const buf = await page.screenshot({ omitBackground: true, type: 'png' });
    // trim transparent borders in a helper page
    const helper = await ctx.newPage();
    const trimmed = await helper.evaluate(async (b64) => {
      const img = new Image();
      img.src = 'data:image/png;base64,' + b64;
      await img.decode();
      const c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
      const g = c.getContext('2d'); g.drawImage(img, 0, 0);
      const d = g.getImageData(0, 0, c.width, c.height).data;
      let x0 = c.width, y0 = c.height, x1 = 0, y1 = 0;
      for (let y = 0; y < c.height; y++) for (let x = 0; x < c.width; x++) {
        if (d[(y * c.width + x) * 4 + 3] > 8) { if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y; }
      }
      if (x1 <= x0 || y1 <= y0) return { empty: true, w: c.width, h: c.height };
      const w = x1 - x0 + 1, h = y1 - y0 + 1;
      const o = document.createElement('canvas'); o.width = w; o.height = h;
      o.getContext('2d').drawImage(c, x0, y0, w, h, 0, 0, w, h);
      return { w, h, x0, y0, data: o.toDataURL('image/png').split(',')[1] };
    }, buf.toString('base64'));
    if (trimmed.data) fs.writeFileSync(path.join(outDir, job.name + '.png'), Buffer.from(trimmed.data, 'base64'));
    console.log(job.name, JSON.stringify({ ...trimmed, data: trimmed.data ? trimmed.data.length : 0 }), JSON.stringify(info));
    await ctx.close();
  }
  await browser.close();
})();
