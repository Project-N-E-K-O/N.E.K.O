// 首页圆钮栏 / 快捷面板 / 设置窗口的真页面检查。
// 不建真实聊天连接（WebSocket 全部拦住），不改真实设置（非 GET 的接口全部本地应答）。
// 用法：node probe.cjs <outDir> <plan.json>
//
// 计划里的一项可以写 "shell": true（或 { "snapshot": { … }, "remoteAccess": { … } }）：页面加载完以后注入一个假的桌面壳
//（tests/frontend/settings_fake_shell.js），读写层换成「通过壳读写」的那一种，桌面端才有的设置行和分区就建得出来。
// 真的桌面端里这些行是在独立的设置窗口里（没有她的管理器），所以有壳时打开设置要写
// window.NekoAvatarMenu.openSettings(null, 'live2d', 分区)。snapshot 是在假壳默认的快照上要改的那几项。
// 一步里写 "printLimit": 数字，可以放宽这一步打印结果的长度（默认 4000 个字符，行很多的面板会被截断）。
const path = require('path');
const fs = require('fs');
const { chromium } = require(require("path").join(__dirname, "..", "..", "..", "..", "frontend", "plugin-manager", "node_modules", "playwright"));

// 开发后端的地址；后端跑在别的端口（或是给工作区单独起的）时用 NEKO_UI_BASE 指过去
const BASE = process.env.NEKO_UI_BASE || 'http://127.0.0.1:48911';
const outDir = process.argv[2];
const plan = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const seedAll = JSON.parse(fs.readFileSync(require("path").join(__dirname, "ls-seed.json"), 'utf8'));
const FAKE_SHELL = path.resolve(__dirname, '../../../../tests/frontend/settings_fake_shell.js');

// 注入假的桌面壳，按计划改它的快照。它自己会换进读写层；没换进去（页面上没有读写层）要说出来，不然后面量到的还是没有壳的样子
async function installShell(page, shell) {
  await page.addScriptTag({ path: FAKE_SHELL });
  const options = shell && typeof shell === 'object' ? shell : {};
  return page.evaluate((opts) => {
    const fake = window.__nekoFakeShell;
    if (!fake) return 'no fake shell on the page';
    if (opts.remoteAccess) Object.assign(fake.remoteAccess, opts.remoteAccess);
    if (opts.snapshot) fake.patchSnapshot(opts.snapshot);
    fake.pushChange();
    const store = window.NekoSettingsStore;
    return store && store.provider === fake.provider.name ? '' : 'the fake shell was not swapped into NekoSettingsStore';
  }, options);
}

(async () => {
  fs.mkdirSync(outDir, { recursive: true });
  const browser = await chromium.launch({ channel: 'chrome', headless: true, args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--mute-audio'] });
  for (const item of plan) {
    const theme = item.theme || 'light';
    const [w, h] = item.viewport || [1600, 900];
    const ctx = await browser.newContext({ viewport: { width: w, height: h }, locale: item.locale || 'zh-CN', colorScheme: theme, deviceScaleFactor: 1 });
    await ctx.addInitScript(([seedObj, isDark, extra]) => {
      try {
        if (!sessionStorage.getItem('__seeded')) {
          for (const [k, v] of Object.entries(seedObj)) localStorage.setItem(k, v);
          for (const [k, v] of Object.entries(extra || {})) localStorage.setItem(k, v);
          localStorage.setItem('neko-dark-mode', isDark ? 'true' : 'false');
          sessionStorage.setItem('__seeded', '1');
        }
      } catch (_) {}
      window.__opened = [];
      const record = (url, name) => { window.__opened.push({ url: String(url), name: String(name || '') }); return { closed: false, focus() {}, close() {} }; };
      window.open = record;
    }, [seedAll, theme === 'dark', item.localStorage || {}]);
    const page = await ctx.newPage();
    const log = [];
    const blocked = [];
    await page.routeWebSocket(/.*/, () => { /* 不连后端：页面这边保持「已打开」 */ });
    await page.route('**/*', async (route) => {
      const req = route.request();
      const url = new URL(req.url());
      // 计划里配了假数据的 GET 接口：直接用假数据应答（拍「登录后有好友」这类真后端给不出来的状态）
      if (req.method() === 'GET' && item.mock && Object.prototype.hasOwnProperty.call(item.mock, url.pathname)) {
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(item.mock[url.pathname]) });
      }
      if (req.method() !== 'GET' && url.pathname.startsWith('/api/')) {
        blocked.push(`${req.method()} ${url.pathname}`);
        return route.fulfill({ status: 200, contentType: 'application/json', body: '{"success":true}' });
      }
      if (item.injectCompact && url.pathname === item.url.split('?')[0] && req.resourceType() === 'document') {
        const resp = await route.fetch();
        let body = await resp.text();
        body = body.replace(/<body class="([^"]*subtitle-web-host[^"]*)"(?![^>]*data-initial-chat-surface-mode)/, '<body class="$1" data-initial-chat-surface-mode="compact"');
        return route.fulfill({ response: resp, body });
      }
      return route.continue();
    });
    page.on('pageerror', (e) => log.push('PAGEERROR ' + String(e).split('\n')[0].slice(0, 300)));
    page.on('console', (m) => { if (m.type() === 'error') log.push('CONSOLE.ERROR ' + m.text().slice(0, 240)); });
    try {
      await page.goto(BASE + item.url, { waitUntil: 'domcontentloaded', timeout: 30000 });
      await page.waitForTimeout(item.wait || 6000);
      if (item.shell) {
        const problem = await installShell(page, item.shell);
        if (problem) log.push('FATAL shell: ' + problem);
      }
      for (const step of item.steps || []) {
        try {
          if (step.click) await page.click(step.click, { timeout: 4000, force: !!step.force });
          else if (step.hover) await page.hover(step.hover, { timeout: 4000, force: !!step.force });
          else if (step.wait) await page.waitForTimeout(step.wait);
          else if (step.eval) { const r = await page.evaluate(step.eval); if (step.print) log.push(`${step.print}: ${JSON.stringify(r)}`.slice(0, step.printLimit || 4000)); }
          else if (step.key) await page.keyboard.press(step.key);
          else if (step.mouse) await page.mouse.click(step.mouse[0], step.mouse[1]);
          else if (step.move) await page.mouse.move(step.move[0], step.move[1], { steps: 6 });
          else if (step.drag) { await page.mouse.move(step.drag[0], step.drag[1]); await page.mouse.down(); await page.mouse.move(step.drag[2], step.drag[3], { steps: 14 }); await page.mouse.up(); }
          else if (step.shot) {
            const file = path.join(outDir, `${item.name}--${step.shot}.png`);
            if (step.clip && Array.isArray(step.clip)) await page.screenshot({ path: file, clip: { x: step.clip[0], y: step.clip[1], width: step.clip[2], height: step.clip[3] } });
            else if (step.clip) { const el = await page.$(step.clip); if (el) await el.screenshot({ path: file }); else log.push('clip target missing ' + step.clip); }
            else await page.screenshot({ path: file });
          }
        } catch (e) {
          log.push(`step ${JSON.stringify(step).slice(0, 90)} failed: ${String(e).split('\n')[0].slice(0, 200)}`);
        }
      }
    } catch (e) {
      log.push('FATAL ' + String(e).split('\n')[0]);
    }
    console.log(`== ${item.name} (${theme})`);
    log.forEach((l) => console.log('   ' + l));
    if (blocked.length) console.log('   blocked writes: ' + Array.from(new Set(blocked)).join(', '));
    await ctx.close();
  }
  await browser.close();
})();
