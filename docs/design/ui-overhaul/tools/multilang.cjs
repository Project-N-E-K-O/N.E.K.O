// 八种语言各拍一张 AI 服务页，拼成两张对比图，同时核对每种语言实际命中的字体、有没有文字溢出；
// 再用样式库直接渲染一张「三类字体 × 八种语言」，逐格核对界面字体、手写体、圆体各自命中的字体。
// 用法：node multilang.cjs            （输出到 ../mockups/shots/api-multilang-*.png 和 fonts-three-kinds-by-language.png，控制台打印字体和溢出）
// 说明：韩文、繁体和字母语言的字体本机不一定装了，这里从 Google Fonts 在线加载，所以要联网。
const fs = require('fs'); const path = require('path');
const ROOT = path.resolve(__dirname, '..');
const { chromium } = require(path.resolve(ROOT, '../../../frontend/plugin-manager/node_modules/playwright'));
const OUT = path.join(ROOT, 'mockups', 'shots');
const slash = (p) => p.split(path.sep).join('/');
const PAGE = 'file:///' + slash(path.join(ROOT, 'mockups', 'api-settings.html'));
const G = 'https://fonts.googleapis.com/css2?';
const KR = G + 'family=Noto+Serif+KR:wght@300;400;500&family=Noto+Sans+KR:wght@300;400;500&family=Gowun+Dodum&display=swap';
const AB = G + 'family=Source+Serif+4:wght@300;400;500&family=Source+Sans+3:wght@300;400;500&family=Nunito:wght@400;500&display=swap';
const TC = G + 'family=Noto+Serif+TC:wght@300;400;500&family=Noto+Sans+TC:wght@300;400;500&display=swap';
const SHEETS = {
  'api-multilang-ja-ko-ru-en': { title: '多语言 · 同一个页面换成日文、韩文、俄文、英文', langs: [
    { key: 'ja', name: '日文', note: '标题 思源宋体日文版，正文 思源黑体日文版，她说的话 寒蝉全圆体', css: [] },
    { key: 'ko', name: '韩文', note: '标题、正文 思源韩文版，她说的话 Gowun Dodum', css: [KR] },
    { key: 'ru', name: '俄文', note: '标题 Source Serif，正文 Source Sans，她说的话 Nunito', css: [AB] },
    { key: 'en', name: '英文', note: '同俄文', css: [AB] },
  ] },
  'api-multilang-zh-es-pt': { title: '多语言 · 其余四种：简体、繁体、西班牙文、葡萄牙文', langs: [
    { key: '', name: '简体中文', note: '基准：思源宋体、思源黑体、寒蝉全圆体', css: [] },
    { key: 'zh-TW', name: '繁体中文', note: '思源繁体版，她说的话 寒蝉全圆体', css: [TC] },
    { key: 'es', name: '西班牙文', note: '同英文', css: [AB] },
    { key: 'pt', name: '葡萄牙文', note: '同英文', css: [AB] },
  ] },
};
(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const ctx = await browser.newContext({ viewport: { width: 1600, height: 900 } });
  for (const [file, sheet] of Object.entries(SHEETS)) {
    const cells = [];
    for (const l of sheet.langs) {
      const page = await ctx.newPage();
      await page.goto(PAGE + '?theme=dark&state=free&clean=1' + (l.key ? '&lang=' + l.key : ''));
      for (const url of l.css) await page.addStyleTag({ url });
      await page.evaluate(() => document.fonts.ready); await page.waitForTimeout(3000); await page.evaluate(() => document.fonts.ready);
      const cdp = await ctx.newCDPSession(page); await cdp.send('DOM.enable'); await cdp.send('CSS.enable');
      const { root } = await cdp.send('DOM.getDocument');
      const used = {};
      for (const [k, sel] of [['title', '.main > h1'], ['name', '.state__name'], ['body', '.plan span'], ['voice', '#bubble']]) {
        const { nodeId } = await cdp.send('DOM.querySelector', { nodeId: root.nodeId, selector: sel });
        used[k] = (await cdp.send('CSS.getPlatformFontsForNode', { nodeId })).fonts.map((x) => x.familyName + ' x' + x.glyphCount).join(' + ');
      }
      // 溢出检查：自身内容超宽，子元素伸出容器，或者气泡压到主区
      const over = await page.evaluate(() => {
        const bad = [];
        for (const e of document.querySelectorAll('.state, .plan, .guide .nk-bubble, .more, .bar__title')) {
          if (!e.offsetParent) continue;
          const r = e.getBoundingClientRect();
          if (e.scrollWidth > e.clientWidth + 1) bad.push(e.className.slice(0, 24) + ':scroll');
          for (const c of e.children) { const cr = c.getBoundingClientRect(); if (cr.width && (cr.right > r.right + 1 || cr.left < r.left - 1)) bad.push(e.className.slice(0, 24) + '>' + (c.className || c.tagName).toString().slice(0, 18)); }
        }
        const b = document.querySelector('#bubble').getBoundingClientRect(); const m = document.querySelector('.main').getBoundingClientRect();
        if (b.left < m.right) bad.push('bubble-overlaps-main:' + Math.round(m.right - b.left));
        return bad;
      });
      console.log(l.key || 'zh-CN', JSON.stringify(used), 'overflow:', JSON.stringify(over));
      const shot = path.join(OUT, `_ml-${l.key || 'zh-CN'}.png`); await page.screenshot({ path: shot }); cells.push({ l, shot }); await page.close();
    }
    const html = `<html><body style="margin:0;background:#15172e;font-family:'Noto Sans SC','Microsoft YaHei UI',sans-serif;color:#eef0ff">
      <div style="padding:34px 40px 12px;font-size:34px;font-weight:300;letter-spacing:.2em">${sheet.title}</div>
      <div style="padding:0 40px 20px;font-size:18px;font-weight:300;letter-spacing:.12em;color:#b9bfe8">字体按语言自动切换，版式和组件不变。</div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:26px;padding:10px 40px 44px">
      ${cells.map((c) => `<div><div style="display:flex;align-items:baseline;gap:16px;margin:0 6px 12px"><span style="font-size:30px;font-weight:500;letter-spacing:.1em">${c.l.name}</span><span style="font-size:17px;font-weight:300;color:#b9bfe8;letter-spacing:.06em">${c.l.note}</span></div>
        <img src="file:///${slash(c.shot)}" style="width:100%;display:block;border-radius:18px;border:1px solid rgba(200,208,255,.35)"></div>`).join('')}
      </div></body></html>`;
    const tmp = path.join(OUT, '_ml.html'); fs.writeFileSync(tmp, html);
    const page = await ctx.newPage(); await page.setViewportSize({ width: 2560, height: 1200 });
    await page.goto('file:///' + slash(tmp)); await page.waitForTimeout(600);
    await page.screenshot({ path: path.join(OUT, file + '.png'), fullPage: true });
    await page.close();
    for (const f of fs.readdirSync(OUT)) if (f.startsWith('_ml')) fs.unlinkSync(path.join(OUT, f));
  }

  // ---------- 第三张：三类字体 × 八种语言，直接用样式库渲染，逐格核对实际命中的字体 ----------
  const HAND_KO = G + 'family=Poor+Story&display=swap';
  const ROWS = [
    ['简体中文', 'zh-CN', 'AI 服务', '更快更稳', '什么都不用填，现在就能聊天哦', ['Noto Serif SC', 'Noto Sans SC', 'Neko Voice Hand', 'Neko Voice Round']],
    ['繁体中文', 'zh-TW', 'AI 服務', '更快更穩', '什麼都不用填，現在就能聊天喔', ['Noto Serif TC', 'Noto Sans TC', 'Neko Voice Hand', 'Neko Voice Round']],
    ['日文', 'ja', 'AI サービス', 'より速く安定', '何も入力しなくていいよ、すぐお話しできるにゃ', ['Noto Serif JP', 'Noto Sans JP', 'Neko Voice Hand', 'Neko Voice Round']],
    ['韩文', 'ko', 'AI 서비스', '더 빠르고 안정적', '아무것도 안 넣어도 바로 이야기할 수 있어요', ['Noto Serif KR', 'Noto Sans KR', 'Poor Story', 'Gowun Dodum']],
    ['英文', 'en', 'AI Service', 'Faster, steadier', 'Nothing to fill in. We can chat right now', ['Source Serif 4', 'Source Sans 3', 'Neko Voice Hand', 'Nunito']],
    ['俄文', 'ru', 'ИИ-сервис', 'Быстрее и стабильнее', 'Ничего заполнять не нужно, можно сразу болтать', ['Source Serif 4', 'Source Sans 3', 'Neko Voice Hand', 'Nunito']],
    ['西班牙文', 'es', 'Servicio de IA', 'Más rápido y estable', 'No hace falta rellenar nada, ¡ya podemos charlar!', ['Source Serif 4', 'Source Sans 3', 'Neko Voice Hand', 'Nunito']],
    ['葡萄牙文', 'pt', 'Serviço de IA', 'Mais rápido e estável', 'Não precisa preencher nada, já dá para conversar!', ['Source Serif 4', 'Source Sans 3', 'Neko Voice Hand', 'Nunito']],
  ];
  const kitCss = 'file:///' + slash(path.join(ROOT, 'kit', 'neko-ui.css'));
  const spec = '<!doctype html><html lang="zh-CN" data-theme="dark"><head><meta charset="utf-8"><link rel="stylesheet" href="' + kitCss + '">'
    + [KR, AB, TC, HAND_KO].map((u) => '<link rel="stylesheet" href="' + u + '">').join('')
    + '<style>body{margin:0;padding:36px 44px 44px;background:var(--nk-bg-grad),var(--nk-bg);color:var(--nk-ink)} h1{margin:0 0 6px;font:300 34px/1.2 "Noto Sans SC",sans-serif;letter-spacing:.2em} .sub{margin:0 0 22px;font:300 18px/1.4 "Noto Sans SC",sans-serif;letter-spacing:.1em;color:var(--nk-ink-2)}'
    + '.g{display:grid;grid-template-columns:130px 250px 230px 1fr 1fr;align-items:center;gap:0 22px} .g>*{display:flex;align-items:center;min-height:88px;box-sizing:border-box;padding:12px 0;border-top:1px solid var(--nk-line)} .g>.hd{min-height:0} .hd{font:400 16px/1 "Noto Sans SC",sans-serif;letter-spacing:.14em;color:var(--nk-ink-3);border-top:0!important} .lg{font:400 18px/1 "Noto Sans SC",sans-serif;letter-spacing:.12em;color:var(--nk-ink-2)}'
    + '.t{font:var(--nk-fw-title) 30px/1.2 var(--nk-font-display);letter-spacing:calc(var(--nk-ls,1)*.18em)} .b{font:300 19px/1.4 var(--nk-font);letter-spacing:calc(var(--nk-ls,1)*.16em)} .nk-bubble{font-size:19px;letter-spacing:calc(var(--nk-ls,1)*.14em);border-radius:22px;padding:12px 20px;max-width:none} .hand .nk-bubble{font-size:21px;letter-spacing:calc(var(--nk-ls,1)*.1em)}</style></head><body class="nk">'
    + '<h1>三类字体 × 八种语言</h1><p class="sub">界面字体（标题、正文）、等身形象说话用的手写体、Q 版小人说话用的圆体。每一格实际命中的字体都由浏览器核对过。</p><div class="g">'
    + '<div class="hd">语言</div><div class="hd">标题</div><div class="hd">正文</div><div class="hd">她说的话 · 手写体（Live2D 等身形象）</div><div class="hd">她说的话 · 圆体（Q 版小人）</div>'
    + ROWS.map((r, i) => '<div class="lg">' + r[0] + '</div><div lang="' + r[1] + '"><span class="t" id="c' + i + '0">' + r[2] + '</span></div><div lang="' + r[1] + '"><span class="b" id="c' + i + '1">' + r[3] + '</span></div><div lang="' + r[1] + '" class="hand"><span class="nk-bubble" id="c' + i + '2">' + r[4] + '</span></div><div lang="' + r[1] + '" data-nk-avatar="pngtuber"><span class="nk-bubble" id="c' + i + '3">' + r[4] + '</span></div>').join('')
    + '</div></body></html>';
  const specFile = path.join(OUT, '_spec.html'); fs.writeFileSync(specFile, spec);
  const sp = await ctx.newPage(); await sp.setViewportSize({ width: 2000, height: 600 });
  await sp.goto('file:///' + slash(specFile)); await sp.evaluate(() => document.fonts.ready); await sp.waitForTimeout(4000); await sp.evaluate(() => document.fonts.ready);
  const cdp3 = await ctx.newCDPSession(sp); await cdp3.send('DOM.enable'); await cdp3.send('CSS.enable'); const doc3 = (await cdp3.send('DOM.getDocument')).root;
  let bad = 0;
  for (const [i, r] of ROWS.entries()) {
    const got = [];
    for (let k = 0; k < 4; k++) {
      const { nodeId } = await cdp3.send('DOM.querySelector', { nodeId: doc3.nodeId, selector: '#c' + i + k });
      const fonts = (await cdp3.send('CSS.getPlatformFontsForNode', { nodeId })).fonts.sort((a, b) => b.glyphCount - a.glyphCount);
      const ok = fonts.length === 1 && fonts[0].familyName.startsWith(r[5][k]);
      if (!ok) bad += 1;
      got.push((ok ? 'ok ' : 'XX ') + fonts.map((x) => x.familyName + ' x' + x.glyphCount).join('+'));
    }
    console.log('fonts', r[1].padEnd(6), got.join(' | '));
  }
  console.log(bad ? 'FONT CHECK FAILED: ' + bad + ' cells' : 'font check: all 32 cells hit the intended font');
  await sp.screenshot({ path: path.join(OUT, 'fonts-three-kinds-by-language.png'), fullPage: true }); await sp.close();
  fs.unlinkSync(specFile);
  await browser.close();
})();
