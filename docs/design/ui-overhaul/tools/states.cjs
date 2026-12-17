// Scripted state screenshots. Usage: node states.cjs <outDir> <plan.json> [themes=light,dark]
// plan: [{ name, url, viewport:[w,h], tour:false, wait:ms, steps:[ {click:sel}|{hover:sel}|{wait:ms}|{eval:js}|{type:[sel,text]}|{key:k}|{shot:suffix, full:true, clip:sel} ] }]
const path = require('path');
const fs = require('fs');
const { chromium } = require(require("path").join(__dirname, "..", "..", "..", "..", "frontend", "plugin-manager", "node_modules", "playwright"));

const BASE = 'http://127.0.0.1:48911';
const outDir = process.argv[2];
const plan = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const themes = (process.argv[4] || 'light,dark').split(',');
const seedAll = JSON.parse(fs.readFileSync(path.join(__dirname, 'ls-seed.json'), 'utf8'));

(async () => {
  fs.mkdirSync(outDir, { recursive: true });
  const browser = await chromium.launch({ channel: 'chrome', headless: true, args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--mute-audio'] });
  for (const theme of themes) {
    for (const item of plan) {
      if (item.themes && !item.themes.includes(theme)) continue;
      const [w, h] = item.viewport || [1600, 900];
      const seed = {};
      for (const [k, v] of Object.entries(seedAll)) {
        if (item.tour && k.startsWith('neko_tutorial_')) continue;
        if (item.fresh) continue;
        seed[k] = v;
      }
      const ctx = await browser.newContext({ viewport: { width: w, height: h }, locale: item.locale || 'zh-CN', colorScheme: theme, deviceScaleFactor: item.dpr || 1 });
      await ctx.addInitScript(([seedObj, isDark]) => {
        try {
          if (!sessionStorage.getItem('__seeded')) {
            for (const [k, v] of Object.entries(seedObj)) localStorage.setItem(k, v);
            localStorage.setItem('neko-dark-mode', isDark ? 'true' : 'false');
            sessionStorage.setItem('__seeded', '1');
          }
        } catch (_) {}
      }, [seed, theme === 'dark']);
      const page = await ctx.newPage();
      const log = [];
      if (item.injectCompact) {
        await page.route((u) => u.pathname === item.url.split('?')[0], async (route) => {
          const resp = await route.fetch();
          let body = await resp.text();
          body = body.replace(/<body class="([^"]*subtitle-web-host[^"]*)"(?![^>]*data-initial-chat-surface-mode)/, '<body class="$1" data-initial-chat-surface-mode="compact"');
          await route.fulfill({ response: resp, body });
        });
      }
      try {
        await page.goto(BASE + item.url, { waitUntil: 'domcontentloaded', timeout: 30000 });
        await page.waitForTimeout(item.wait || 4000);
        for (const step of item.steps || []) {
          try {
            if (step.click) await page.click(step.click, { timeout: 4000, force: !!step.force });
            else if (step.hover) await page.hover(step.hover, { timeout: 4000, force: !!step.force });
            else if (step.wait) await page.waitForTimeout(step.wait);
            else if (step.eval) { const r = await page.evaluate(step.eval); if (step.print) log.push(JSON.stringify(r).slice(0, 3000)); }
            else if (step.type) await page.fill(step.type[0], step.type[1], { timeout: 4000 });
            else if (step.key) await page.keyboard.press(step.key);
            else if (step.mouse) await page.mouse.click(step.mouse[0], step.mouse[1]);
            else if (step.move) await page.mouse.move(step.move[0], step.move[1]);
            else if (step.shot) {
              const file = path.join(outDir, `${item.name}--${step.shot}--${theme}.png`);
              if (step.clip) {
                const el = await page.$(step.clip);
                if (el) await el.screenshot({ path: file }); else log.push('clip target missing ' + step.clip);
              } else await page.screenshot({ path: file, fullPage: !!step.full });
            }
          } catch (e) {
            log.push(`step ${JSON.stringify(step).slice(0, 80)} failed: ${String(e).split('\n')[0].slice(0, 160)}`);
          }
        }
      } catch (e) {
        log.push('goto failed: ' + String(e).slice(0, 160));
      }
      console.log(`[${theme}] ${item.name}: ${log.length ? log.join(' || ') : 'ok'}`);
      await ctx.close();
    }
  }
  await browser.close();
})();
