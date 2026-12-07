// 门禁：名字下面那一行小字（说明、状态）在真页面上的两条规矩。
//
//   1. 只占一行。在它实际显示的宽度里量，折到第二行就算超了（负责人 2026-12-07：「说明文字有点太长了」
//      「空间音频下面都变成两行了」）。
//   2. 同一组里，说明要么都有、要么都没有。一组 = 一张卡里的那一块勾选格，或者一张卡里的那几行（卡头不算）。
//      出过的事：「外观」四行里只有一行带说明、「画面」两行里只有一行带（负责人：「那干脆统一去掉啊——
//      为什么有这么多小的不统一的细节呢」）。
//
// 句号的规矩（末尾不加句号、一条只写一句）不用开页面，在 design-lint.cjs 里查。
//
// 用法：node copy-check.cjs            只查简体中文，半分钟
//       node copy-check.cjs all        八种语言都查，定稿前跑
//       node copy-check.cjs en,ru      查指定的几种
//       node copy-check.cjs --shell    查桌面端才有的那些行：注入一个假的桌面壳（见 probe.cjs），按独立设置窗口的建法
//                                      （没有她的管理器）把设置窗口各分区再查一遍，连同展开的折叠组。可以带语言，比如 all --shell。
//                                      不带这个开关时查的东西和以前一样，两种都要跑
// 什么时候跑：加了、改了任何一条说明或状态文字以后；往一张卡里加了一行以后。
//
// 借 probe.cjs 开页面（不建聊天连接、不改真实设置），后端要在 48911 上跑着。
// 测试页是免费线路、没有桌面壳，只有在这个状态下会出现的字才量得到；桌面端才有的行用 --shell 查。
const fs = require('fs');
const os = require('os');
const path = require('path');
const { spawnSync } = require('child_process');

const ALL = ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'ru', 'es', 'pt'];
const args = process.argv.slice(2);
const shellMode = args.includes('--shell');
const arg = args.find((value) => !value.startsWith('-')) || 'zh-CN';
const langs = arg === 'all' ? ALL : arg.split(',');

// 在页面里跑：量 rootSel 里的小字。withGroups 为真时顺带查「同一组里说明有的有、有的没有」
const scan = (rootSel, withGroups) => `(() => {
  const visible = (el) => !!el.offsetParent;
  const linesOf = (el) => {
    const style = getComputedStyle(el);
    const lineHeight = parseFloat(style.lineHeight) || parseFloat(style.fontSize) * 1.4;
    const pad = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
    return Math.round((el.getBoundingClientRect().height - pad) / lineHeight);
  };
  const wraps = [];
  const mixed = [];
  document.querySelectorAll(${JSON.stringify(rootSel)}).forEach((root) => {
    if (!(visible(root) || getComputedStyle(root).position === 'fixed')) return;
    root.querySelectorAll('.nk-setrow__hint, .nk-check__hint, .nk-disclosure__hint, .neko-mic-action-sub-label, [data-i18n$=Hint], [data-i18n$=hint]').forEach((el) => {
      if (!visible(el)) return;
      const text = (el.textContent || '').trim();
      if (!text) return;
      const lines = linesOf(el);
      if (lines >= 2) wraps.push([lines, text.slice(0, 60)]);
    });
    if (!${withGroups ? 'true' : 'false'}) return;
    const nameOf = (item) => ((item.querySelector('.nk-check__title, .nk-setrow__title, label') || {}).textContent || '').trim();
    const hasHint = (item) => { const hint = item.querySelector('.nk-check__hint, .nk-setrow__hint'); return !!(hint && visible(hint) && hint.textContent.trim()); };
    const judge = (items, where) => {
      const shown = items.filter(visible);
      if (shown.length < 2) return;
      const withHint = shown.filter(hasHint);
      if (withHint.length && withHint.length < shown.length) {
        mixed.push([where, withHint.map(nameOf).join('、'), shown.filter((item) => !hasHint(item)).map(nameOf).join('、')]);
      }
    };
    root.querySelectorAll('.nk-groupcard').forEach((card) => {
      const cardName = ((card.querySelector('.nk-groupcard__title, .nk-setrow--head .nk-setrow__title, .nk-setrow--head label') || {}).textContent || '（没有卡头的卡）').trim();
      card.querySelectorAll(':scope > .nk-checks').forEach((grid) => judge(Array.from(grid.querySelectorAll(':scope > .nk-check')), cardName + ' 的勾选格'));
      judge(Array.from(card.querySelectorAll(':scope > .nk-setrow:not(.nk-setrow--head)')), cardName + ' 的各行');
    });
    // 折叠组（只在桌面端的分区里有）：展开以后里面的那几行也是一组
    root.querySelectorAll('.nk-disclosure').forEach((group) => {
      const groupName = ((group.querySelector(':scope > .nk-disclosure__head .nk-disclosure__title') || {}).textContent || '折叠组').trim();
      judge(Array.from(group.querySelectorAll(':scope > .nk-disclosure__body > .nk-setrow')), '「' + groupName + '」里的各行');
    });
  });
  return { wraps, mixed };
})()`;

const SHOW_BAR = "(() => { const bar = document.getElementById('live2d-floating-buttons'); if (bar) bar.style.display = 'flex'; const lock = document.getElementById('live2d-lock-icon'); if (lock) lock.style.display = 'block'; })()";
const TOGGLE_VOICE = "document.querySelector('.live2d-trigger-btn').click()";
const SECTIONS = [['chat', '对话'], ['voice', '语音'], ['avatar', '形象'], ['privacy', '隐私'], ['appearance', '外观'], ['social', '喵宇宙'], ['advanced', '进阶'], ['desktop', '桌面']];

// ── 有壳的时候（--shell）────────────────────────────────
// 和 align-check.cjs 的 --shell 一个做法：测试页上注入假壳，按独立设置窗口的建法打开（管理器传 null）
const shellState = (partial) => `(() => { window.__nekoFakeShell.patchSnapshot(${JSON.stringify(partial)}).pushChange(); return 1; })()`;
const UNFOLD = "(() => { for (let round = 0; round < 3; round += 1) document.querySelectorAll('.nk-set__section:not([hidden]) .nk-disclosure__head[aria-expanded=false]').forEach((head) => head.click()); return 1; })()";
const CUSTOM_STARTUP = { startup: { selection: { source: 'custom' }, media: { asset: 'wave.gif', kind: 'image', width: 640, height: 480, animated: true }, layout: { aspectRatio: 'custom' } } };
// [名字, 打开哪个分区（空着就是接着上一处）, 打开以后再做的事]
const SHELL_SURFACES = SECTIONS.map(([id, name]) => [`设置（有壳）· ${name}`, id, []]).concat([
  ['设置（有壳）· 桌面，折叠组都展开', '', [shellState(CUSTOM_STARTUP), UNFOLD]],
  ['设置（有壳）· 快捷键', 'hotkeys', []],
  ['设置（有壳）· 关于', 'about', []],
  ['设置（有壳）· 喵宇宙，已登录', 'social', [shellState({ desktopAccount: { loggedIn: true, displayName: 'Neko Tester', email: 'tester@example.test', avatarUrl: 'hue:200' } })]],
  ['设置（有壳）· 形象，她不在桌面上', 'avatar', [shellState({ petPrefs: { available: false } })]],
]);

const shellPlan = () => langs.map((lang) => {
  const steps = [{ eval: SHOW_BAR }, { wait: 900 }];
  SHELL_SURFACES.forEach(([name, id, then]) => {
    if (id) steps.push({ eval: `window.NekoAvatarMenu.openSettings(null, 'live2d', '${id}') && 1` }, { wait: 900 });
    if (id === 'social') steps.push({ eval: "document.querySelectorAll('[data-neko-visit-settings-entry]').forEach((node) => { node.style.display = ''; }) || 1" }, { wait: 200 });
    then.forEach((code) => { steps.push({ eval: code }, { wait: 600 }); });
    steps.push({ eval: scan('.nk-set__section:not([hidden])', true), print: `copy|${lang}|${name}`, printLimit: 200000 });
  });
  return { name: 'day', url: `/test?lang=${lang}`, injectCompact: true, theme: 'light', wait: 10000, viewport: [1600, 1100], locale: lang, localStorage: { i18nextLng: lang }, shell: true, steps };
});

const plan = shellMode ? shellPlan() : langs.map((lang) => {
  const steps = [{ eval: SHOW_BAR }, { wait: 900 }, { eval: TOGGLE_VOICE }, { wait: 1600 }, { eval: scan('#live2d-popup-mic', false), print: `copy|${lang}|语音面板` }];
  [['screen', '屏幕共享子窗']].forEach(([key, name]) => {
    steps.push({ eval: `document.querySelector('#live2d-popup-mic [data-neko-mic-main-action=${key}]').click()` }, { wait: 1000 }, { eval: scan('.neko-mic-subwindow', false), print: `copy|${lang}|${name}` });
  });
  steps.push({ eval: TOGGLE_VOICE }, { wait: 600 });
  SECTIONS.forEach(([id, name]) => {
    steps.push({ eval: `window.NekoAvatarMenu.openSettings(window.live2dManager, 'live2d', '${id}') && 1` }, { wait: 900 });
    // 串门那张卡要发布开关开着才显示：这里只是把它露出来量版面，不改任何设置
    if (id === 'social') steps.push({ eval: "document.querySelectorAll('[data-neko-visit-settings-entry]').forEach((node) => { node.style.display = ''; }) || 1" }, { wait: 200 });
    steps.push({ eval: scan('.nk-set__section:not([hidden])', true), print: `copy|${lang}|设置 · ${name}` });
  });
  return { name: 'day', url: `/test?lang=${lang}`, injectCompact: true, theme: 'light', wait: 10000, viewport: [1600, 1100], locale: lang, localStorage: { i18nextLng: lang }, steps };
});

const work = fs.mkdtempSync(path.join(os.tmpdir(), 'neko-copy-check-'));
const planFile = path.join(work, 'plan.json');
fs.writeFileSync(planFile, JSON.stringify(plan));
const run = spawnSync(process.execPath, [path.join(__dirname, 'probe.cjs'), path.join(work, 'out'), planFile], { encoding: 'utf8', maxBuffer: 32 * 1024 * 1024 });
const output = (run.stdout || '') + (run.stderr || '');
fs.rmSync(work, { recursive: true, force: true });

let seen = 0;
const problems = [];
const broken = [];
output.split('\n').forEach((line) => {
  const text = line.trim();
  if (text.startsWith('step ') && text.includes(' failed: ')) { broken.push(text.slice(0, 200)); return; }
  if (!text.startsWith('copy|')) return;
  const cut = text.indexOf(': ');
  const [, lang, surface] = text.slice(0, cut).split('|');
  seen += 1;
  let result;
  try { result = JSON.parse(text.slice(cut + 2)); } catch (_) { broken.push(`${lang} ${surface}：结果读不出来`); return; }
  result.wraps.forEach(([lines, sample]) => problems.push(`${lang} · ${surface}：折成了 ${lines} 行「${sample}」`));
  result.mixed.forEach(([where, withHint, without]) => problems.push(`${lang} · ${surface} · ${where}：有的有说明（${withHint}），有的没有（${without}）`));
});

if (shellMode) output.split('\n').forEach((line) => { if (line.includes('FATAL shell: ')) broken.push(line.trim().slice(0, 200)); });
const expected = langs.length * (shellMode ? SHELL_SURFACES.length : 2 + SECTIONS.length);
if (seen !== expected || broken.length) {
  console.log(`没跑完：应该看 ${expected} 处，实际看了 ${seen} 处。`);
  broken.forEach((text) => console.log(`  ${text}`));
  if (!seen) console.log(output.split('\n').slice(-12).join('\n'));
  process.exit(2);
}
if (!problems.length) {
  console.log(`看了 ${seen} 处（${langs.join('、')}${shellMode ? '；有壳' : ''}），名字下面的小字都是一行，同一组里的说明也是齐的。`);
  process.exit(0);
}
console.log(`有问题 ${problems.length} 处${shellMode ? '（有壳）' : ''}：`);
problems.forEach((text) => console.log(`  ✗ ${text}`));
process.exit(1);
