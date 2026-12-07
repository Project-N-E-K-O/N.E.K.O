// 实测：同一个页面、同一个渲染进程里，先用系统字体画好一屏中文，再把字体切成网页字体，量切换前后的差。
// 每个场景开全新的浏览器跑 RUNS 次，取中位数。control 场景不切字体，只等同样久，用来看本底波动。
const fs = require('fs'); const path = require('path'); const { execSync } = require('child_process');
const { chromium } = require(require("path").join(__dirname, "..", "..", "..", "..", "frontend", "plugin-manager", "node_modules", "playwright"));
const S = __dirname; const REPO = require("path").resolve(__dirname, "..", "..", "..", "..").replace(/\\/g, "/");
const slash = (p) => p.split(path.sep).join('/');
const F = {
  roundTtf: 'file:///' + REPO + '/docs/design/ui-overhaul/kit/fonts/chillround-src/ChillRoundF-v3.0.ttf',
  roundWoff2: 'file:///' + slash(path.join(S, 'round-full.woff2')),
  roundSub: 'file:///' + slash(path.join(S, 'round-gb2312.woff2')),
  handTtf: 'file:///' + REPO + '/frontend/react-neko-chat/public/assets/Yozai-Medium.ttf',
  handWoff2: 'file:///' + slash(path.join(S, 'hand-full.woff2')),
};
const flat = []; (function walk(o) { if (typeof o === 'string') flat.push(o); else if (o && typeof o === 'object') Object.values(o).forEach(walk); })(JSON.parse(fs.readFileSync(REPO + '/static/locales/zh-CN.json', 'utf8')));
const all = flat.join('').split('').filter((c) => c.charCodeAt(0) > 0x2e7f).join('');
const LIGHT = all.slice(0, 1500), HEAVY = all.slice(0, 60000);
const distinct = (t) => new Set(t.split('')).size;
console.log('light', LIGHT.length, 'chars /', distinct(LIGHT), 'distinct | heavy', HEAVY.length, 'chars /', distinct(HEAVY), 'distinct');

const SCEN = [
  { key: 'control', label: '不切字体（本底波动）', faces: [], text: LIGHT },
  { key: 'declared', label: '声明了圆体和手写体但文字没用到', faces: [['H', F.handTtf, 'truetype'], ['R', F.roundTtf, 'truetype']], noswap: true, text: LIGHT },
  { key: 'round-ttf', label: '圆体 TTF 整包', faces: [['R', F.roundTtf, 'truetype']], text: LIGHT },
  { key: 'round-woff2', label: '圆体 WOFF2 整包', faces: [['R', F.roundWoff2, 'woff2']], text: LIGHT },
  { key: 'round-sub', label: '圆体 常用字 WOFF2', faces: [['R', F.roundSub, 'woff2']], text: LIGHT },
  { key: 'hand-ttf', label: '现有手写体 TTF（现状）', faces: [['H', F.handTtf, 'truetype']], text: LIGHT },
  { key: 'hand-woff2', label: '手写体 WOFF2 整包', faces: [['H', F.handWoff2, 'woff2']], text: LIGHT },
  { key: 'both', label: '手写体 + 圆体同一个窗口都用', faces: [['H', F.handTtf, 'truetype'], ['R', F.roundTtf, 'truetype']], text: LIGHT },
  { key: 'round-ttf-heavy', label: '圆体 TTF 整包，长文本', faces: [['R', F.roundTtf, 'truetype']], text: HEAVY },
];
const RUNS = Number(process.argv[2] || 3);
const median = (a) => { const s = [...a].sort((x, y) => x - y); return s[Math.floor(s.length / 2)]; };

function pageHtml(sc) {
  const faces = sc.faces.map((f) => `@font-face{font-family:"${f[0]}";src:url("${f[1]}") format("${f[2]}");}`).join('\n');
  const n = Math.max(1, sc.faces.length);
  const blocks = Array.from({ length: n }, (_, i) => `<div class="t" id="t${i}"></div>`).join('');
  return `<!doctype html><meta charset="utf-8"><style>${faces} body{margin:20px;width:900px} .t{font:20px/1.6 'Noto Sans SC','Microsoft YaHei UI',sans-serif}</style>${blocks}<script>
    const raf2 = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    window.fill = async (text) => { document.querySelectorAll('.t').forEach((e) => { e.textContent = text; }); document.body.offsetHeight; await raf2(); };
    window.swap = async (fams) => { const t0 = performance.now();
      document.querySelectorAll('.t').forEach((e, i) => { if (fams[i]) e.style.fontFamily = '"' + fams[i] + '", sans-serif'; });
      document.body.offsetHeight;                       // 强制排版，字体这时才开始加载
      await document.fonts.ready; const t1 = performance.now(); document.body.offsetHeight; await raf2(); const t2 = performance.now();
      return { loadMs: t1 - t0, paintedMs: t2 - t0 }; };
    window.fontStatus = () => [...document.fonts].map((f) => f.family + ':' + f.status).join(',');
  </script>`;
}
function procStats(pids) {
  const out = execSync('powershell -NoProfile -Command "Get-Process -Id ' + pids.join(',') + ' | ForEach-Object { $_.Id.ToString() + \' \' + $_.PrivateMemorySize64 + \' \' + $_.WorkingSet64 }"', { encoding: 'utf8' });
  const m = {}; out.trim().split(/\r?\n/).forEach((l) => { const [id, priv, ws] = l.trim().split(' ').map(Number); m[id] = { priv, ws }; }); return m;
}
async function snapshot(browser) {
  const cdp = await browser.newBrowserCDPSession();
  const info = (await cdp.send('SystemInfo.getProcessInfo')).processInfo; await cdp.detach();
  const stats = procStats(info.map((p) => p.id));
  const sum = (type, k) => info.filter((p) => !type || p.type === type).reduce((a, p) => a + ((stats[p.id] || {})[k] || 0), 0);
  const cpu = (type) => info.filter((p) => !type || p.type === type).reduce((a, p) => a + p.cpuTime, 0);
  return { rPriv: sum('renderer', 'priv'), aPriv: sum(null, 'priv'), rWs: sum('renderer', 'ws'), aWs: sum(null, 'ws'), rCpu: cpu('renderer'), aCpu: cpu(null) };
}
(async () => {
  const MB = (b) => (b / 1048576).toFixed(1);
  const results = {};
  for (const sc of SCEN) {
    if (process.argv[3] && process.argv[3] !== sc.key) continue;
    const file = path.join(S, '_page-' + sc.key + '.html'); fs.writeFileSync(file, pageHtml(sc));
    const runs = [];
    for (let i = 0; i < RUNS; i++) {
      const browser = await chromium.launch({ channel: 'chrome', headless: true });
      const ctx = await browser.newContext({ viewport: { width: 1000, height: 800 } }); const page = await ctx.newPage();
      await page.goto('file:///' + slash(file));
      await page.evaluate((text) => window.fill(text), sc.text);
      await page.waitForTimeout(4000);
      const before = await snapshot(browser);
      const t = await page.evaluate((fams) => window.swap(fams), sc.noswap ? [] : sc.faces.map((f) => f[0]));
      await page.waitForTimeout(4000);
      const after = await snapshot(browser);
      // 核对：文字真的是用这款字体画的
      const cdp = await ctx.newCDPSession(page); await cdp.send('DOM.enable'); await cdp.send('CSS.enable'); const { root } = await cdp.send('DOM.getDocument');
      const used = [];
      for (let k = 0; k < Math.max(1, sc.faces.length); k++) { const { nodeId } = await cdp.send('DOM.querySelector', { nodeId: root.nodeId, selector: '#t' + k }); used.push((await cdp.send('CSS.getPlatformFontsForNode', { nodeId })).fonts.map((x) => x.familyName + (x.isCustomFont ? '*' : '') + ' x' + x.glyphCount).join('+')); }
      runs.push({ dRPriv: after.rPriv - before.rPriv, dAPriv: after.aPriv - before.aPriv, dRWs: after.rWs - before.rWs, dAWs: after.aWs - before.aWs, dRCpu: after.rCpu - before.rCpu, dACpu: after.aCpu - before.aCpu, loadMs: t.loadMs, paintedMs: t.paintedMs, status: await page.evaluate(() => window.fontStatus()), used: used.join(' | ') });
      await browser.close();
    }
    const med = {}; for (const k of ['dRPriv', 'dAPriv', 'dRWs', 'dAWs', 'dRCpu', 'dACpu', 'loadMs', 'paintedMs']) { med[k] = median(runs.map((r) => r[k])); med[k + 'All'] = runs.map((r) => r[k]); }
    med.status = runs[0].status; med.used = runs[0].used; results[sc.key] = med; fs.unlinkSync(file);
    console.log(`${sc.key.padEnd(16)} 渲染进程提交内存 +${MB(med.dRPriv)} MB [${runs.map((r) => MB(r.dRPriv)).join(', ')}] | 全部进程 +${MB(med.dAPriv)} MB | 渲染进程工作集 +${MB(med.dRWs)} MB | CPU 渲染 +${med.dRCpu.toFixed(2)}s 全部 +${med.dACpu.toFixed(2)}s | 字体就绪 ${med.loadMs.toFixed(0)} ms [${runs.map((r) => r.loadMs.toFixed(0)).join(', ')}] 画完 ${med.paintedMs.toFixed(0)} ms | ${med.status || '无'} | ${med.used}`);
  }
  fs.writeFileSync(path.join(S, 'results.json'), JSON.stringify(results, null, 1));
})();
