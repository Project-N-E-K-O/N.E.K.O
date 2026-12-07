// Batch screenshot of N.E.K.O pages. Usage:
//   node capture.cjs <outDir> <theme: light|dark|both> [nameFilterRegex]
const path = require('path');
const fs = require('fs');
const { chromium } = require(require("path").join(__dirname, "..", "..", "..", "..", "frontend", "plugin-manager", "node_modules", "playwright"));

const BASE = 'http://127.0.0.1:48911';
const outDir = process.argv[2];
const themeArg = process.argv[3] || 'both';
const filter = process.argv[4] ? new RegExp(process.argv[4]) : null;
const seed = JSON.parse(fs.readFileSync(path.join(__dirname, 'ls-seed.json'), 'utf8'));

const PAGES = [
  ['index-compact', '/web_chat_compact', 10000],
  ['index-full', '/', 9000],
  ['index-live2d', '/test', 12000],
  ['api_key', '/api_key', 4000],
  ['character_card_manager', '/character_card_manager', 5000],
  ['model_manager', '/model_manager', 9000],
  ['memory_browser', '/memory_browser', 5000],
  ['voice_clone', '/voice_clone', 4000],
  ['voice_identity', '/voice_identity', 4000],
  ['cloudsave_manager', '/cloudsave_manager', 4000],
  ['live2d_emotion_manager', '/live2d_emotion_manager', 6000],
  ['vrm_emotion_manager', '/vrm_emotion_manager', 5000],
  ['mmd_emotion_manager', '/mmd_emotion_manager', 5000],
  ['live2d_parameter_editor', '/live2d_parameter_editor', 6000],
  ['theater', '/theater', 5000],
  ['watch_together', '/watch_together', 4000],
  ['social_hub', '/social_hub', 5000],
  ['jukebox', '/jukebox', 4000],
  ['jukebox_manager', '/jukebox/manager', 4000],
  ['card_maker', '/card_maker', 5000],
  ['emote_maker', '/emote_maker', 5000],
  ['avatar_tool_editor', '/avatar_tool_editor', 4000],
  ['chat', '/chat', 6000],
  ['chat_full', '/chat_full', 6000],
  ['subtitle', '/subtitle', 3000],
  ['agenthud', '/agenthud', 3000],
  ['toast', '/toast', 2500],
  ['cookies_login', '/cookies_login', 3000],
  ['visit_persona', '/visit_persona', 3000],
  ['theme_packages', '/theme_packages', 4000],
  ['soccer_demo', '/soccer_demo', 5000],
  ['badminton_demo', '/badminton_demo', 5000],
  ['air_basketball', '/air_basketball', 5000],
  ['drawing_guess_demo', '/drawing_guess_demo', 5000],
];

(async () => {
  fs.mkdirSync(outDir, { recursive: true });
  const browser = await chromium.launch({ channel: 'chrome', headless: true, args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--mute-audio'] });
  const themes = themeArg === 'both' ? ['light', 'dark'] : [themeArg];
  const report = [];
  for (const theme of themes) {
    const ctx = await browser.newContext({ viewport: { width: 1600, height: 900 }, locale: 'zh-CN', colorScheme: theme, deviceScaleFactor: 1 });
    await ctx.addInitScript(([seedObj, isDark]) => {
      try {
        if (!sessionStorage.getItem('__seeded')) {
          for (const [k, v] of Object.entries(seedObj)) localStorage.setItem(k, v);
                    localStorage.setItem('neko-dark-mode', isDark ? 'true' : 'false');
          sessionStorage.setItem('__seeded', '1');
        }
      } catch (_) {}
    }, [seed, theme === 'dark']);
    for (const [name, route, waitMs] of PAGES) {
      if (filter && !filter.test(name)) continue;
      const page = await ctx.newPage();
      const errors = [];
      page.on('pageerror', (e) => errors.push(String(e).slice(0, 200)));
      let status = 0;
      try {
        const resp = await page.goto(BASE + route, { waitUntil: 'domcontentloaded', timeout: 30000 });
        status = resp ? resp.status() : 0;
        await page.waitForTimeout(waitMs);
        const file = path.join(outDir, `${name}--${theme}.png`);
        await page.screenshot({ path: file });
        const meta = await page.evaluate(() => ({
          title: document.title,
          lang: document.documentElement.lang,
          dataTheme: document.documentElement.getAttribute('data-theme'),
          scrollH: document.documentElement.scrollHeight,
          bodyBg: getComputedStyle(document.body).backgroundColor,
          fonts: getComputedStyle(document.body).fontFamily.slice(0, 80),
        }));
        report.push({ name, theme, status, ...meta, errors: errors.slice(0, 3) });
        // full-page capture for long scrolling pages
        if (meta.scrollH > 1000 && !/^index|chat|subtitle|agenthud|toast|demo|basketball/.test(name)) {
          await page.screenshot({ path: path.join(outDir, `${name}--${theme}--full.png`), fullPage: true });
        }
      } catch (e) {
        report.push({ name, theme, status, error: String(e).slice(0, 200) });
      }
      await page.close();
    }
    await ctx.close();
  }
  await browser.close();
  fs.writeFileSync(path.join(outDir, `_report-${themeArg}${filter ? '-partial' : ''}.json`), JSON.stringify(report, null, 1));
  for (const r of report) console.log([r.status, r.name, r.theme, 'lang=' + r.lang, 'scrollH=' + r.scrollH, 'bg=' + r.bodyBg, r.error || '', (r.errors || []).join(' | ')].join('  '));
})();
