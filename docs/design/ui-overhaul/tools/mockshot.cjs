// Usage: node mockshot.cjs <outDir> <htmlFile> <w>x<h> name=query [name=query ...]
const path = require('path'); const fs = require('fs');
const { chromium } = require(require("path").join(__dirname, "..", "..", "..", "..", "frontend", "plugin-manager", "node_modules", "playwright"));
(async () => {
  const [outDir, file, size, ...shots] = process.argv.slice(2);
  const [w, h] = size.split('x').map(Number);
  fs.mkdirSync(outDir, { recursive: true });
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const page = await browser.newPage({ viewport: { width: w, height: h } });
  const errs = []; page.on('pageerror', (e) => errs.push(String(e))); page.on('console', (m) => { if (m.type() === 'error') errs.push(m.text()); });
  for (const s of shots) {
    const i = s.indexOf('='); const name = s.slice(0, i); let query = s.slice(i + 1); let full = false;
    if (query.endsWith('!full')) { full = true; query = query.slice(0, -5); }
    await page.goto('file:///' + file.split(String.fromCharCode(92)).join('/') + (query ? '?' + query : ''));
    await page.waitForTimeout(700);
    await page.evaluate(() => document.fonts.ready); await page.waitForTimeout(1500); await page.evaluate(() => document.fonts.ready);   // 等在线字体
    await page.screenshot({ path: path.join(outDir, name + '.png'), fullPage: full });
  }
  console.log('done', shots.length, errs.slice(0, 5).join(' | '));
  await browser.close();
})();
