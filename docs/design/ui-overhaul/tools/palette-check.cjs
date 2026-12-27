// 配色检查：登记表里的每一套配色（含未启用的），必备的变量有没有值、字和记号看不看得清。
//
// 配色的登记表在 static/theme-manager.js（window.nekoTheme.palettes），变量在 static/css/neko-ui.css。
// 这个工具开一张只有样式库的空白页，逐套把 <html> 上的 data-theme、data-nk-palette 设好，
// 在真的玻璃和卡片里读出每个变量算出来的颜色，按下面的及格线量对比度：
//   正文、说明文字、主色的字，对各自的底       不低于 4.5
//   图标、勾选格里的记号、控件的边             不低于 3
//   点亮上的字                                 不低于 4.5；晴窗是已知例外（规范 5.2），只打印不算错
// 另外检查：规范 2.3 节列的变量都有值、颜色变量确实是颜色；不是默认配色的那几套，确实盖了变量
//（一个变量都没盖，多半是登记了却忘了写样式，或者选择器写错了）。
//
// 用法（在仓库根目录）：
//   node docs/design/ui-overhaul/tools/palette-check.cjs        有不及格的就以非零退出，并说清是哪一套哪一项
//   node docs/design/ui-overhaul/tools/palette-check.cjs -v     把每一项的数字都打出来
//
// 量的是变量本身：折光图叠在玻璃上会让底色再暗一点点，这里不算（晴窗里它只会让深色的字对比度略降，幅度在 0.2 以内）。
const path = require('path');
const { chromium } = require(process.env.NEKO_TEST_PLAYWRIGHT_MODULE || './playwright.cjs');

const ROOT = path.resolve(__dirname, '../../../..');
const STYLE = path.join(ROOT, 'static/css/neko-ui.css');
const THEME = path.join(ROOT, 'static/theme-manager.js');
const VERBOSE = process.argv.includes('-v') || process.argv.includes('--verbose');

// 规范 2.3 节的变量。color: true 的必须能当颜色用
const REQUIRED = [
  ['--nk-lit-a', true], ['--nk-lit-b', true], ['--nk-lit', false], ['--nk-on-lit', true], ['--nk-on-lit-mark', true], ['--nk-on-lit-mark-shadow', false], ['--nk-paw-shadow-mask', false],
  ['--nk-lit-shadow', false], ['--nk-lit-glow', false],
  ['--nk-primary', true], ['--nk-primary-ink', true], ['--nk-icon', true], ['--nk-primary-soft', true],
  ['--nk-pink', true], ['--nk-star', true], ['--nk-star-corner', false],
  ['--nk-sky-a', true], ['--nk-sky-b', true], ['--nk-glass-sky', false], ['--nk-glass-ice', false],
  ['--nk-refract', false], ['--nk-refract-opacity', false],
  ['--nk-card', true], ['--nk-card-edge', true], ['--nk-card-shadow', false],
  ['--nk-line', true], ['--nk-line-strong', true], ['--nk-orb-edge', true], ['--nk-shadow-1', false],
  ['--nk-ink-sky', true], ['--nk-ink-sky-2', true], ['--nk-ink', true], ['--nk-ink-2', true], ['--nk-ink-3', true],
  // 冰晶和卡片里的字实际用的是这三个（玻璃的类拿它们把 --nk-ink 这一组换回来），要和上面三个一起改
  ['--nk-ink-ice', true], ['--nk-ink-ice-2', true], ['--nk-ink-ice-3', true],
  ['--nk-edge', true],
  // 分类色（使魔种类的牌子、图表）和代码高亮：样式库 9.9 节
  ['--nk-cat-1', true], ['--nk-cat-2', true], ['--nk-cat-3', true], ['--nk-cat-4', true], ['--nk-cat-5', true], ['--nk-on-cat', true],
  ['--nk-code-word', true], ['--nk-code-text', true], ['--nk-code-num', true], ['--nk-code-name', true], ['--nk-code-type', true], ['--nk-code-note', true],
  ['--nk-code-bg', true], ['--nk-add-soft', true], ['--nk-add-ink', true], ['--nk-del-soft', true],
  ['--nk-t-fast', false], ['--nk-t-base', false], ['--nk-t-slow', false], ['--nk-t-glow', false], ['--nk-ease', false],
];

// 在页面里跑：读出这一套配色的各个颜色，算好对比度交回来
function measure({ required }) {
  const root = document.documentElement;
  const probeIn = (id) => document.getElementById(id);
  const SENTINEL = 'rgb(1, 2, 3)';
  // 把一个颜色写法（变量或直接的颜色）放到某个容器里算出来，返回 [r, g, b, a]（0–255，a 是 0–1）；不是颜色返回 null
  function resolve(host, expression) {
    host.style.color = SENTINEL;
    const node = host.firstElementChild;
    node.style.color = '';
    node.style.color = expression;
    const computed = getComputedStyle(node).color;
    // 不是颜色的话这条声明作废，继承到的是哨兵色
    if (computed === SENTINEL && expression !== SENTINEL) return null;
    return parse(computed);
  }
  function parse(text) {
    let match = /^rgba?\(([^)]+)\)$/.exec(text);
    if (match) {
      const parts = match[1].split(/[,/\s]+/).filter(Boolean).map(Number);
      return [parts[0], parts[1], parts[2], parts.length > 3 ? parts[3] : 1];
    }
    match = /^color\(srgb\s+([^)]+)\)$/.exec(text);
    if (match) {
      const parts = match[1].split(/[/\s]+/).filter(Boolean).map(Number);
      return [parts[0] * 255, parts[1] * 255, parts[2] * 255, parts.length > 3 ? parts[3] : 1];
    }
    return null;
  }
  const over = (bottom, top) => {
    const alpha = top[3];
    return [0, 1, 2].map((i) => top[i] * alpha + bottom[i] * (1 - alpha)).concat(1);
  };
  const mid = (a, b) => [0, 1, 2].map((i) => (a[i] + b[i]) / 2).concat(1);
  const luminance = (color) => {
    const [r, g, b] = color.slice(0, 3).map((value) => {
      const unit = value / 255;
      return unit <= 0.03928 ? unit / 12.92 : Math.pow((unit + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const contrast = (a, b) => {
    const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
    return (hi + 0.05) / (lo + 0.05);
  };
  const raw = (name) => getComputedStyle(root).getPropertyValue(name).trim();

  const sky = probeIn('pc-sky');
  const ice = probeIn('pc-ice');
  const card = probeIn('pc-card');
  const bare = probeIn('pc-root');

  const missing = [];
  const notColor = [];
  required.forEach(([name, isColor]) => {
    if (!raw(name)) { missing.push(name); return; }
    if (isColor && !resolve(bare, `var(${name})`)) notColor.push(name);
  });

  // 底色
  const skyA = resolve(bare, 'var(--nk-sky-a)');
  const skyB = resolve(bare, 'var(--nk-sky-b)');
  const iceStops = (raw('--nk-glass-ice').match(/#[0-9a-f]{3,8}\b|rgba?\([^)]*\)|color\([^)]*\)/gi) || [])
    .map((token) => resolve(bare, token)).filter(Boolean);
  const cardFill = resolve(bare, 'var(--nk-card)');
  const litA = resolve(bare, 'var(--nk-lit-a)');
  const litB = resolve(bare, 'var(--nk-lit-b)');
  const problems = [];
  if (!skyA || !skyB) problems.push('晴空的两端（--nk-sky-a / --nk-sky-b）读不出颜色');
  if (iceStops.length < 1) problems.push('内容区的底（--nk-glass-ice）里读不出颜色');
  if (!cardFill) problems.push('卡片的底（--nk-card）读不出颜色');
  if (!litA || !litB) problems.push('点亮的两头（--nk-lit-a / --nk-lit-b）读不出颜色');
  if (problems.length) return { missing, notColor, problems, rows: [], signature: '' };

  const iceTop = iceStops[0];
  const iceBottom = iceStops[iceStops.length - 1];
  const grounds = {
    sky: [['上端', skyA], ['下端', skyB]],
    ice: [['上端', iceTop], ['下端', iceBottom]],
    card: [['上端', over(iceTop, cardFill)], ['下端', over(iceBottom, cardFill)]],
    lit: [['起头', litA], ['正中', mid(litA, litB)], ['那一头', litB]],
  };
  // 晴空上的次要按钮：抬起一层的底（--nk-surface-2）叠在晴空上；按钮的字是主色的字，不跟晴空里的图标色
  const raised = resolve(sky, 'var(--nk-surface-2)');
  if (raised) grounds.skyButton = [['上端', over(skyA, raised)], ['下端', over(skyB, raised)]];
  // 晴空上的浅底按钮：主色的浅底（--nk-primary-soft）叠在晴空上；字按底取 --nk-tonal-ink
  const soft = resolve(sky, 'var(--nk-primary-soft)');
  if (soft) grounds.skyTonal = [['上端', over(skyA, soft)], ['下端', over(skyB, soft)]];
  // 内容区、卡片上的浅底按钮：同一层浅底叠在冰晶、卡片上；字取 --nk-tonal-ink（这两处是主色的字）
  const iceSoft = resolve(ice, 'var(--nk-primary-soft)');
  if (iceSoft) grounds.iceTonal = grounds.ice.map(([spot, fill]) => [spot, over(fill, iceSoft)]);
  const cardSoft = resolve(card, 'var(--nk-primary-soft)');
  if (cardSoft) grounds.cardTonal = grounds.card.map(([spot, fill]) => [spot, over(fill, cardSoft)]);
  // 危险按钮：危险的浅底（--nk-danger-soft）叠在晴空、冰晶、卡片上；字是 --nk-danger
  [['sky', sky], ['ice', ice], ['card', card]].forEach(([where, host]) => {
    const dangerSoft = resolve(host, 'var(--nk-danger-soft)');
    if (dangerSoft) grounds[`${where}Danger`] = grounds[where].map(([spot, fill]) => [spot, over(fill, dangerSoft)]);
  });
  const hosts = {
    sky, ice, card, lit: bare, skyButton: sky, skyTonal: sky,
    iceTonal: ice, cardTonal: card, skyDanger: sky, iceDanger: ice, cardDanger: card,
  };

  // 牌子：五个分类色当底；镂空的牌子是反过来的，有色的字压在纸面上
  const CATS = [1, 2, 3, 4, 5];
  CATS.forEach((n) => { grounds[`cat${n}`] = [['牌子', resolve(bare, `var(--nk-cat-${n})`)]]; hosts[`cat${n}`] = bare; });
  grounds.paper = [['纸面', resolve(bare, 'var(--nk-surface-solid)')]];
  hosts.paper = bare;
  // 代码块、改动块：各自的浅底叠在冰晶和卡片上
  const codeSoft = resolve(ice, 'var(--nk-code-bg)');
  const onCode = codeSoft ? [...grounds.ice, ...grounds.card].map(([spot, fill], index) => [`${index < 2 ? '内容区' : '卡片'}${spot}`, over(fill, codeSoft)]) : null;
  if (onCode) grounds.code = onCode;
  hosts.code = ice;
  [['codeAdd', '--nk-add-soft'], ['codeDel', '--nk-del-soft']].forEach(([where, name]) => {
    const tint = resolve(ice, `var(${name})`);
    if (tint && onCode) grounds[where] = onCode.map(([spot, fill]) => [spot, over(fill, tint)]);
    hosts[where] = ice;
  });

  const rows = [];
  const add = (label, where, name, min, kind) => {
    // 底读不出来（比如抬起一层的底不是颜色）：这一项记成读不出
    const fills = grounds[where] || [['', null]];
    const numbers = fills.map(([spot, fill]) => {
      const ink = resolve(hosts[where], `var(${name})`);
      if (!ink || !fill) return [spot, null];
      return [spot, contrast(over(fill, ink), fill)];
    });
    rows.push({ label, where, name, min, kind, numbers });
  };
  add('晴空上的字', 'sky', '--nk-ink', 4.5, 'text');
  add('晴空上的次要字', 'sky', '--nk-ink-2', 4.5, 'text');
  add('晴空上的图标', 'sky', '--nk-icon', 3, 'mark');
  add('晴空上控件的边', 'sky', '--nk-edge', 3, 'mark');
  add('晴空上次要按钮的字', 'skyButton', '--nk-primary-ink-base', 4.5, 'text');
  add('晴空上浅底按钮的字', 'skyTonal', '--nk-tonal-ink', 4.5, 'text');
  add('晴空上危险按钮的字', 'skyDanger', '--nk-danger', 4.5, 'text');
  add('内容区上浅底按钮的字', 'iceTonal', '--nk-tonal-ink', 4.5, 'text');
  add('内容区上危险按钮的字', 'iceDanger', '--nk-danger', 4.5, 'text');
  add('内容区上的字', 'ice', '--nk-ink', 4.5, 'text');
  add('内容区上的说明', 'ice', '--nk-ink-2', 4.5, 'text');
  add('内容区上最淡的字', 'ice', '--nk-ink-3', 4.5, 'text');
  add('卡片上的字', 'card', '--nk-ink', 4.5, 'text');
  add('卡片上的说明', 'card', '--nk-ink-2', 4.5, 'text');
  add('卡片上最淡的字', 'card', '--nk-ink-3', 4.5, 'text');
  add('卡片上主色的字', 'card', '--nk-primary-ink', 4.5, 'text');
  add('卡片上控件的边', 'card', '--nk-edge', 3, 'mark');
  add('卡片上浅底按钮的字', 'cardTonal', '--nk-tonal-ink', 4.5, 'text');
  add('卡片上危险按钮的字', 'cardDanger', '--nk-danger', 4.5, 'text');
  CATS.forEach((n) => {
    add(`分类色 ${n} 牌子上的字`, `cat${n}`, '--nk-on-cat', 4.5, 'text');
    add(`分类色 ${n} 当字（种类的短名）`, 'ice', `--nk-cat-${n}`, 4.5, 'text');
    add(`分类色 ${n} 镂空牌子的字`, 'paper', `--nk-cat-${n}`, 4.5, 'text');
  });
  [['关键字', 'word'], ['字符串', 'text'], ['数字', 'num'], ['函数和键', 'name'], ['类型', 'type'], ['注释', 'note']].forEach(([what, name]) => {
    add(`代码里的${what}`, 'code', `--nk-code-${name}`, 4.5, 'text');
  });
  add('代码的正文', 'code', '--nk-ink', 4.5, 'text');
  add('代码块里最淡的字（行号）', 'code', '--nk-ink-3', 4.5, 'text');
  add('加的一行：正文', 'codeAdd', '--nk-ink', 4.5, 'text');
  add('加的一行：加号', 'codeAdd', '--nk-add-ink', 4.5, 'text');
  add('加的一行：行号', 'codeAdd', '--nk-ink-2', 4.5, 'text');
  add('减的一行：正文', 'codeDel', '--nk-ink', 4.5, 'text');
  add('减的一行：减号', 'codeDel', '--nk-danger', 4.5, 'text');
  add('减的一行：行号', 'codeDel', '--nk-ink-2', 4.5, 'text');
  add('点亮上的字', 'lit', '--nk-on-lit', 4.5, 'onlit');
  add('勾选格里的记号', 'lit', '--nk-on-lit-mark', 3, 'onlit-mark');

  // 这一套和别的套比的时候用：几个最要紧的变量算出来的值
  const signature = ['--nk-lit-a', '--nk-lit-b', '--nk-on-lit', '--nk-sky-a', '--nk-sky-b', '--nk-glass-ice', '--nk-card', '--nk-ink', '--nk-line', '--nk-star', '--nk-pink']
    .map((name) => raw(name)).join(' | ');
  return { missing, notColor, problems, rows, signature };
}

async function launchBrowser() {
  const requestedChannel = process.env.NEKO_TEST_BROWSER_CHANNEL;
  if (requestedChannel) {
    return chromium.launch({ channel: requestedChannel, headless: true });
  }
  if (!process.env.CI) {
    try {
      return await chromium.launch({ channel: 'chrome', headless: true });
    } catch (_) {}
  }
  return chromium.launch({ headless: true });
}

(async () => {
  const browser = await launchBrowser();
  const page = await browser.newPage();
  const pageErrors = [];
  page.on('pageerror', (error) => pageErrors.push(String(error)));
  await page.setContent(`<!doctype html><html><head><meta charset="utf-8"></head><body>
    <div id="pc-root"><i></i></div>
    <div class="nk nk-glass--sky" id="pc-sky"><i></i></div>
    <div class="nk nk-glass--ice"><div id="pc-ice"><i></i></div><div class="nk-card" id="pc-card"><i></i></div></div>
  </body></html>`);
  await page.addStyleTag({ path: STYLE });
  await page.addScriptTag({ path: THEME });
  const palettes = await page.evaluate(() => window.nekoTheme.palettes.list({ includeUnreleased: true }));
  if (!palettes.length) {
    console.error('登记表是空的：static/theme-manager.js 里没有登记任何配色。');
    await browser.close();
    process.exit(1);
  }

  const results = [];
  for (const palette of palettes) {
    // 用产品里换配色的那个接口来换（它会连带把日夜换好），换完核对 <html> 上的两个属性
    const shown = await page.evaluate(async (id) => {
      window.nekoTheme.palettes.set(id);
      await new Promise((resolve) => setTimeout(resolve, 0));
      const root = document.documentElement;
      return [root.getAttribute('data-theme'), root.getAttribute('data-nk-palette')];
    }, palette.id);
    const expected = [palette.base === 'dark' ? 'dark' : null, palette.id];
    if (shown[0] !== expected[0] || shown[1] !== expected[1]) {
      console.error(`换到 ${palette.id} 以后 <html> 上是 data-theme=${shown[0]}、data-nk-palette=${shown[1]}，应该是 ${expected[0]}、${expected[1]}。`);
      await browser.close();
      process.exit(1);
    }
    results.push({ palette, measured: await page.evaluate(measure, { required: REQUIRED }) });
  }
  await browser.close();

  // 每种底的默认配色：第一套已启用的
  const defaultOf = {};
  palettes.forEach((palette) => { if (palette.released && !defaultOf[palette.base]) defaultOf[palette.base] = palette.id; });
  const signatureOf = Object.fromEntries(results.map(({ palette, measured }) => [palette.id, measured.signature]));

  let failed = 0;
  const number = (value) => (value === null ? '读不出' : value.toFixed(2));
  results.forEach(({ palette, measured }) => {
    const baseName = palette.base === 'dark' ? '夜间' : '日间';
    const lines = [];
    const fail = (text) => { failed += 1; lines.push('  ✗ ' + text); };
    measured.missing.forEach((name) => fail(`${name} 没有值`));
    measured.notColor.forEach((name) => fail(`${name} 不是一个颜色`));
    measured.problems.forEach((text) => fail(text));
    const isDefault = defaultOf[palette.base] === palette.id;
    if (!isDefault && defaultOf[palette.base] && measured.signature && measured.signature === signatureOf[defaultOf[palette.base]]) {
      fail(`和${baseName}的默认配色（${defaultOf[palette.base]}）没有任何差别：登记了，但样式库里没有盖变量，或者选择器没对上`);
    }
    measured.rows.forEach((row) => {
      const text = `${row.label}（${row.name}）：` + row.numbers.map(([spot, value]) => `${spot} ${number(value)}`).join('，') + `；要 ${row.min}`;
      const low = row.numbers.some(([, value]) => value === null || value < row.min);
      // 晴窗的两处已知例外（规范 5.2）：点亮上的白字（美术稿的颜色）；
      // 勾选格里的白肉垫（白、不描边、底下垫一点柔和的投影。这里量的是白对渐变本身，1.8 到 2.0；
      // 投影把肉垫边上托到 2.4 左右，仍然不到 3）。别的配色不享受
      if (low && (row.kind === 'onlit' || row.kind === 'onlit-mark') && palette.id === 'qingchuang') {
        lines.push('  ○ 已知的例外，不算错：' + text);
      } else if (low) {
        fail(text);
      } else if (VERBOSE) {
        lines.push('  ✓ ' + text);
      }
    });
    console.log(`【${palette.label} ${palette.id}｜建在${baseName}上｜${palette.released ? '已启用' : '未启用'}】`);
    if (lines.length) console.log(lines.join('\n'));
    else console.log('  都及格。');
  });
  if (pageErrors.length) {
    failed += pageErrors.length;
    console.log('页面报错：\n  ' + pageErrors.join('\n  '));
  }
  console.log(failed ? `\n有 ${failed} 处不及格。` : `\n${results.length} 套配色都及格。`);
  process.exit(failed ? 1 : 0);
})().catch((error) => { console.error(error); process.exit(1); });
