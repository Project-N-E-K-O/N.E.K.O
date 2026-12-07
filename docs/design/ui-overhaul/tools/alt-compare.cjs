// 日间中文：团队提的另一种字体组合 对 现在的方案；外加「她的话」手写体和圆体的特写、手写体在各语言里的样子
const fs = require('fs'); const path = require('path');
const { chromium } = require(require("path").join(__dirname, "..", "..", "..", "..", "frontend", "plugin-manager", "node_modules", "playwright"));
const OUT = __dirname;
const M = require("url").pathToFileURL(require("path").join(__dirname, "..", "mockups")).href + "/";
const YOZAI = require("url").pathToFileURL(require("path").join(__dirname, "..", "..", "..", "..", "frontend", "react-neko-chat", "public", "assets", "Yozai-Medium.ttf")).href;
const slash = (p) => p.split(path.sep).join('/');
const INK = '#243056', INK2 = '#5a6690', BG = 'linear-gradient(165deg,#c9defc 0%,#d9e3ff 50%,#ebe4fb 100%)';
const head = (t, s) => `<div style="padding:34px 44px 10px;font-size:34px;font-weight:300;letter-spacing:.2em;color:${INK}">${t}</div><div style="padding:0 44px 18px;font-size:18px;font-weight:300;letter-spacing:.1em;color:${INK2}">${s}</div>`;
const label = (a, b) => `<div style="display:flex;align-items:baseline;gap:16px;margin:0 6px 12px"><span style="font-size:28px;font-weight:500;letter-spacing:.1em;color:${INK}">${a}</span><span style="font-size:17px;font-weight:300;color:${INK2};letter-spacing:.06em">${b}</span></div>`;
const img = (p) => `<img src="file:///${slash(p)}" style="width:100%;display:block;border-radius:18px;border:1px solid rgba(70,90,160,.25);box-shadow:0 10px 30px -14px rgba(40,60,130,.4)">`;
const page0 = (inner) => `<html><body style="margin:0;background:${BG};font-family:'Noto Sans SC','Microsoft YaHei UI',sans-serif">${inner}</body></html>`;

(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const ctx = await browser.newContext({ viewport: { width: 1600, height: 900 } });
  const ctx2 = await browser.newContext({ viewport: { width: 1600, height: 900 }, deviceScaleFactor: 2 });
  async function open(c, url) { const p = await c.newPage(); await p.goto(url); await p.evaluate(() => document.fonts.ready); await p.waitForTimeout(1500); await p.evaluate(() => document.fonts.ready); return p; }
  async function fontsOf(c, p, sels) {
    const cdp = await c.newCDPSession(p); await cdp.send('DOM.enable'); await cdp.send('CSS.enable'); const { root } = await cdp.send('DOM.getDocument'); const out = {};
    for (const [k, sel] of sels) { const { nodeId } = await cdp.send('DOM.querySelector', { nodeId: root.nodeId, selector: sel }); if (!nodeId) { out[k] = '-'; continue; } out[k] = (await cdp.send('CSS.getPlatformFontsForNode', { nodeId })).fonts.map((x) => x.familyName).join('+'); }
    return out;
  }

  // ---------- 图一：整页对比 ----------
  const ROWS = [
    { name: 'AI 服务 · 默认页', alt: 'alt/api-settings.html?state=free&clean=1', cur: 'api-settings.html?theme=light&state=free&clean=1', sels: [['大标题', '.main > h1'], ['线路名', '.state__name'], ['卡片名', '.plan b'], ['按钮', '.state .nk-btn'], ['她的话', '#bubble']] },
    { name: 'AI 服务 · 选服务商', alt: 'alt/api-settings.html?state=pick&clean=1', cur: 'api-settings.html?theme=light&state=pick&clean=1', sels: [['服务商名', '.prov b'], ['她的话', '#bubble']] },
    { name: '首页 · 菜单', alt: 'alt/home.html?state=menu&clean=1', cur: 'home.html?theme=light&wall=light&state=menu&clean=1', sels: [['角色名', '.quick__name'], ['磁贴', '.nk-tile'], ['她的话', '.chat__text']] },
  ];
  let cells = '';
  for (const [i, r] of ROWS.entries()) {
    for (const side of ['alt', 'cur']) {
      const p = await open(ctx, M + r[side]);
      console.log(r.name, side, JSON.stringify(await fontsOf(ctx, p, r.sels)));
      const shot = path.join(OUT, `_alt-${i}-${side}.png`); await p.screenshot({ path: shot }); await p.close();
      cells += `<div>${label((side === 'alt' ? '新组合' : '现在的方案') + '　' + r.name, i === 0 ? (side === 'alt' ? '大标题宋体；名字、按钮黑体常规；她的话手写体' : '标题和名字宋体；按钮细黑体；她的话圆体') : '')}${img(shot)}</div>`;
    }
  }
  fs.writeFileSync(path.join(OUT, '_s1.html'), page0(head('日间 · 中文　团队提的字体组合 对 现在的方案', '左列是新组合，右列是现在的方案。版式、颜色、组件完全一样，只有字体和字重不同。') + `<div style="display:grid;grid-template-columns:1fr 1fr;gap:30px 26px;padding:10px 44px 46px">${cells}</div>`));
  let sp = await ctx.newPage(); await sp.setViewportSize({ width: 2560, height: 1200 }); await sp.goto('file:///' + slash(path.join(OUT, '_s1.html'))); await sp.waitForTimeout(600);
  await sp.screenshot({ path: path.join(OUT, 'compare-6-alt-day.png'), fullPage: true }); await sp.close();

  // ---------- 图二：她的话特写 + 各语言 ----------
  const CLOSE = [
    { name: 'Q 版小人（PNGTuber）', url: 'alt/api-settings.html?state=free&clean=1', sel: '.guide', pad: [20, 20, 20, 10] },
    { name: 'Live2D 旁的聊天条', url: 'alt/home.html?state=idle&clean=1', sel: '.chat', pad: [60, 30, 330, 30], grow: true },
  ];
  let closeCells = '';
  for (const [i, c] of CLOSE.entries()) {
    for (const v of ['hand', 'round']) {
      const p = await open(ctx2, M + c.url + '&voice=' + v);
      const box = await p.evaluate((sel) => { const r = document.querySelector(sel).getBoundingClientRect(); return { x: r.x, y: r.y, w: r.width, h: r.height }; }, c.sel);
      const clip = { x: Math.max(0, box.x - c.pad[0]), y: Math.max(0, box.y - c.pad[1] - (c.grow ? 250 : 0)), width: 0, height: 0 };
      clip.width = Math.min(1600 - clip.x, box.w + c.pad[0] + c.pad[2]); clip.height = Math.min(900 - clip.y, box.h + c.pad[1] + c.pad[3] + (c.grow ? 250 : 0));
      const shot = path.join(OUT, `_close-${i}-${v}.png`); await p.screenshot({ path: shot, clip }); await p.close();
      closeCells += `<div>${label(c.name, v === 'hand' ? '手写体' : '圆体')}${img(shot)}</div>`;
    }
  }
  const LINES = [
    ['简体中文', 'zh-CN', '什么都不用填，现在就能聊天哦'], ['繁体中文', 'zh-TW', '什麼都不用填，現在就能聊天喔'], ['日文', 'ja', '何も入力しなくていいよ、すぐお話しできるにゃ'],
    ['英文', 'en', 'Nothing to fill in. We can chat right now'], ['俄文', 'ru', 'Ничего заполнять не нужно, можно сразу болтать'], ['西班牙文', 'es', 'No hace falta rellenar nada, ¡ya podemos charlar!'],
    ['葡萄牙文', 'pt', 'Não precisa preencher nada, já dá para conversar!'], ['韩文', 'ko', '아무것도 안 넣어도 바로 이야기할 수 있어요'],
  ];
  const spec = `<style>@font-face{font-family:"Hand";src:url("${YOZAI}") format("truetype")} .ln{display:grid;grid-template-columns:150px 1fr;align-items:center;gap:18px;padding:13px 26px;border-top:1px solid rgba(70,90,160,.16)} .ln:first-child{border-top:0} .ln b{font:400 18px/1 'Noto Sans SC',sans-serif;letter-spacing:.14em;color:${INK2}} .ln span{font:400 30px/1.3 "Hand",'Malgun Gothic',sans-serif;color:${INK}} .ln i{font:300 15px/1 'Noto Sans SC',sans-serif;font-style:normal;color:#b0542e;margin-left:16px;letter-spacing:.06em}</style>
    <div style="margin:0 44px 46px;border-radius:26px;background:rgba(255,255,255,.72);border:1px solid rgba(70,90,160,.2);padding:8px 0">${LINES.map((l) => `<div class="ln"><b>${l[0]}</b><span lang="${l[1]}" id="sp-${l[1]}">${l[2]}${l[1] === 'ko' ? '<i>字库里没有韩文，这一行是系统黑体</i>' : ''}</span></div>`).join('')}</div>`;
  fs.writeFileSync(path.join(OUT, '_s2.html'), page0(head('她说的话 · 手写体还是圆体', '上面是同一句话换两种字体的特写；下面是现有手写体（悠哉字体）在八种语言里的实际样子。') + `<div style="display:grid;grid-template-columns:1fr 1fr;gap:26px;padding:10px 44px 34px">${closeCells}</div>` + head('现有手写体在各语言里', '除了韩文，七种语言字库里都有。') + spec));
  sp = await ctx.newPage(); await sp.setViewportSize({ width: 2000, height: 1200 }); await sp.goto('file:///' + slash(path.join(OUT, '_s2.html'))); await sp.evaluate(() => document.fonts.ready); await sp.waitForTimeout(2500);
  console.log('specimen fonts', JSON.stringify(await fontsOf(ctx, sp, LINES.map((l) => [l[1], '#sp-' + l[1]]))));
  await sp.screenshot({ path: path.join(OUT, 'compare-7-voice-hand.png'), fullPage: true }); await sp.close();
  await browser.close();
  for (const f of fs.readdirSync(OUT)) if (f.startsWith('_')) fs.unlinkSync(path.join(OUT, f));
})();
