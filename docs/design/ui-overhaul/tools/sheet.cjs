// Build contact sheets from screenshots. Usage: node sheet.cjs <shotDir> <outDir> <suffixRegex e.g. "--light\\.png$"> <sheetPrefix> [cols] [perSheet]
const path = require('path');
const fs = require('fs');
const { chromium } = require(require("path").join(__dirname, "..", "..", "..", "..", "frontend", "plugin-manager", "node_modules", "playwright"));

const [shotDir, outDir, suffix, prefix, colsArg, perArg] = process.argv.slice(2);
const cols = Number(colsArg || 2);
const per = Number(perArg || 6);
const re = new RegExp(suffix);

(async () => {
  fs.mkdirSync(outDir, { recursive: true });
  const files = fs.readdirSync(shotDir).filter((f) => re.test(f)).sort();
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const cellW = 800;
  const page = await browser.newPage({ viewport: { width: cellW * cols + 8 * (cols + 1), height: 900 } });
  let idx = 0;
  for (let i = 0; i < files.length; i += per) {
    const group = files.slice(i, i + per);
    const html = `<html><body style="margin:0;background:#888;font:600 15px/1.2 sans-serif">
      <div style="display:grid;grid-template-columns:repeat(${cols},${cellW}px);gap:8px;padding:8px">
      ${group.map((f) => `<div style="position:relative;background:#fff"><img src="${require('url').pathToFileURL(path.resolve(shotDir, f)).href}" style="width:${cellW}px;display:block"><div style="position:absolute;left:0;top:0;background:#e11;color:#fff;padding:3px 8px">${f.replace(/\.png$/, '')}</div></div>`).join('')}
      </div></body></html>`;
    const tmp = path.join(outDir, `_tmp_${prefix}.html`);
    fs.writeFileSync(tmp, html);
    await page.goto(require('url').pathToFileURL(path.resolve(tmp)).href);
    await page.waitForTimeout(400);
    idx += 1;
    const out = path.join(outDir, `${prefix}-${String(idx).padStart(2, '0')}.jpg`);
    await page.screenshot({ path: out, fullPage: true, type: 'jpeg', quality: 82 });
    console.log(out, group.length);
    fs.unlinkSync(tmp);
  }
  await browser.close();
})();
