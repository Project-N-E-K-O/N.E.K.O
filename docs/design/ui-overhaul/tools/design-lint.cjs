// 设计自查里机器能查的那一半。两部分：
//   1. 查源码（不用起后端）：颜色有没有跑出色板。
//      - 样式表里，颜色只该写在设计变量的定义里（--nk-xxx: ...）；别处出现的彩色字面量要报。
//      - 页面自己定义的变量（neko-avatar-menu.css 里的 --nk-orb-* 之类）用的颜色，要离基础色板里某个颜色足够近；
//        离得远的就是「自己调出来的新颜色」，要报。确实需要时在那一行写注释「色板外：理由」，写了理由的不报。
//      - 新界面的脚本里不许写死颜色。
//      - 幽灵按钮（nk-btn--ghost）只许出现在窗口标题栏（.nk-page-header / .nk-titlebar）或取消/关闭/收起等退出动作上，正文里的入口与工具不得用它（见 4.2）。
//      - 新界面的样式表（PAGE_CSS）里不写自带滚动条的样式：::-webkit-scrollbar*、scrollbar-color、scrollbar-width（none 除外）、scrollbar-gutter。
//        滚动条由样式库的浮动滚动条统一画；例外登记在 SCROLLBAR_EXCEPTIONS。
//   2. 查真页面（要起后端，加 --page）：能显示全的面板有没有出滚动提示、面板有没有被压矮、亮起状态的图标和底色对比够不够；
//      再把每个面板里所有元素的颜色扫一遍：夜间是星辉，主色是金，界面里出现天蓝就是有地方没跟着主题换；
//      日间是品牌蓝，不用金色，出现金色或黄色就报。豁免圆钮亮起时角上的那颗星，
//      另外「离开」的状态点、音量进了增强区的滑块、警告色是有含义的颜色，不算。
//      每个面板里的字也读一遍：字体是不是样式库那几款、字号在不在七档里、字重有没有超过 500。
//   要查哪些面板，是从入口数出来的：她身边每一颗圆钮点开的东西都要在这里（语音面板和子窗、快捷面板、设置窗口、喵宇宙）。
// 用法：node design-lint.cjs            只查源码
//       node design-lint.cjs --page     两部分都查（日间、夜间各一遍）
// 有问题时退出码是 1。
const fs = require('fs');
const path = require('path');

const ROOT = require("path").resolve(__dirname, "..", "..", "..", "..");
const BASE_CSS = path.join(ROOT, 'static/css/neko-ui.css');
const PAGE_CSS = [
  'static/css/neko-avatar-menu.css',
  'static/css/neko-avatar-menu-app.css',
  'static/css/neko-settings-window.css',
  'static/css/social-hub.css',
  'static/css/neko-page.css',
  'static/css/theater_selector.css',
  'static/css/cloudsave_manager.css',
  'static/css/voice_identity.css',
  'static/css/voice_clone.css',
  'static/css/avatar_tool_editor.css',
  'static/css/agent-task-hud.css',
  'static/css/agent-plugin-views.css',
  'static/css/minimized-chat-message.css',
  'static/css/visit_persona_window.css',
  'static/css/card_maker.css',
  'static/css/cookies_login.css',
  'static/css/cookies_guide.css',
  'static/css/feedback_devices.css',
  'static/css/storage-location.css',
  'static/css/music_ui.css',
  'static/css/jukebox_window.css',
  'static/css/jukebox_manager.css',
  'static/css/survey-modal.css',
  'static/css/touch-config.css',
  'static/css/avatar-reaction-bubble.css',
  'static/css/visit-cat-scene.css',
  'static/css/social-embed.css',
  'static/css/emote_maker.css',
  'static/css/model_manager.css',
  'static/css/model-profiler.css',
  'static/css/subtitle.css',
  'static/css/toast_window.css',
  'static/css/emotion_manager_shared.css',
  'static/css/live2d_emotion_manager.css',
  'static/css/vrm_emotion_manager.css',
  'static/css/mmd_emotion_manager.css',
  'static/css/live2d_parameter_editor.css',
  'static/css/character_card_manager.css',
  'static/css/character_personality_onboarding.css',
  'static/css/api_key_settings.css',
  'static/css/memory_browser.css',
  'static/css/memory_browser_imprint.css',
  'static/css/memory_browser_profile.css',
  'static/css/memory_browser_recent.css',
  'static/css/memory_browser_history.css',
  'static/css/memory_browser_sheet.css',
  'static/css/memory_browser_panels.css',
  'static/game/games/watch-together/watch-together.css',
].map((f) => path.join(ROOT, f));
// 设置窗口的分区分在三个文件里：她的设置在 avatar-ui-menu.js，「桌面」「关于」在 -app.js，「快捷键」在 -hotkeys.js；
// 快捷面板里「喵能力」那一行在 -power.js
const MENU_JS = ['static/avatar/avatar-ui-menu.js', 'static/avatar/avatar-ui-menu-app.js', 'static/avatar/avatar-ui-menu-power.js', 'static/avatar/avatar-ui-menu-hotkeys.js'];
const NEW_UI_JS = ['static/neko-ui.js', ...MENU_JS, 'frontend/app-shell/src/settings/app-settings-window.ts', 'static/avatar/avatar-ui-icons.js', 'static/agent-hud/agent-hud-view.js'].map((f) => path.join(ROOT, f));
// 原来美术画的图标上的颜色（static/icons/*_on.png、locked_icon.png），也算色板
const BRAND_ART = ['#4bd4ff', '#3fc0ff', '#48b6fd'];
const NEAR = 14;      // 和色板里最近的颜色差多少以内算「在色板里」（CIE76 色差）
// 滚动条由样式库的浮动滚动条统一画（data-nk-scrollbar="float"，加载了样式库的页面自动生效），新界面的样式表不再写自己的。
// 铺开期间只报数；铺开完了（控制台那个 PR）改成 true，算错。
const SCROLLBAR_RULE_STRICT = true;
// 例外登记在这里并写明原因：{ file: 'static/css/xxx.css', match: 声明里的子串、/正则/，或几个这样的列表, count: 几处, why: '为什么' }。
// 选择器按整条选择器的原文比（'#x::-webkit-scrollbar' 也认得 -thumb、-track），属性按「名: 值」比。
// count 是这份文件里登记的处数：命中的前 count 处不报，在「留意」里列一行带上理由；多出来的照样报错，
// 所以在登记过的文件里新写一处也拦得住。删掉旧的以后处数变少，「留意」里会提醒把 count 改小（到 0 就去掉这一条）。
// 拦不住的只有一种：同一份文件里删一处旧的、同时加一处新的，处数不变。这个靠评审看改动。
const SCROLLBAR_IN_NATIVE_CHAT = '聊天窗 chat.html 整页标了 data-nk-scrollbar="native"（桌面壳的紧凑聊天窗只认上报的几何，浮动滑块画不进去），'
  + '这份样式在那里也加载，自带滚动条的样子在那里仍然生效';
// 存量：统一滚动条铺开时这些页面已经有别的改动在做，没有去改。它们只在加载了样式库的页面上用，在那里这些声明已经不起作用
// （样式库藏自带滚动条的规则带 !important；藏掉以后 scrollbar-gutter、thin 也不占宽度，Chrome 158 实测 0px）。
// 改到这一页时顺手删掉，并把这一条从名单里去掉。名单只减不加：新写的照样报错。
const SCROLLBAR_LEFTOVER = '存量，在浮动滚动条范围里已经不起作用；改这一页时顺手删掉、从名单去掉';
const SCROLLBAR_EXCEPTIONS = [
  { file: 'static/css/subtitle.css', count: 8, why: SCROLLBAR_IN_NATIVE_CHAT,
    match: ['#subtitle-scroll::-webkit-scrollbar', 'scrollbar-width: thin', 'scrollbar-color: var(--nk-line-strong) transparent', 'scrollbar-color: transparent transparent', 'scrollbar-gutter: auto'] },
  { file: 'static/css/minimized-chat-message.css', count: 1, why: `${SCROLLBAR_IN_NATIVE_CHAT}；和 scrollbar-width: none 配对的 webkit 藏法`,
    match: '.neko-minimized-message-copy::-webkit-scrollbar' },
  { file: 'static/css/agent-plugin-views.css', count: 4, why: SCROLLBAR_IN_NATIVE_CHAT,
    match: ['#agent-content-tabs.nk-tabs::-webkit-scrollbar', 'scrollbar-width: thin', 'scrollbar-color: var(--nk-line) transparent'] },
  { file: 'static/css/agent-task-hud.css', count: 1, why: `${SCROLLBAR_IN_NATIVE_CHAT}；和 scrollbar-width: none 配对的 webkit 藏法`,
    match: '.nkh-list::-webkit-scrollbar' },
  { file: 'static/css/card_maker.css', count: 2, why: SCROLLBAR_LEFTOVER, match: 'scrollbar-gutter: stable' },
  { file: 'static/css/cookies_login.css', count: 1, why: SCROLLBAR_LEFTOVER, match: 'scrollbar-gutter: stable' },
  { file: 'static/css/emotion_manager_shared.css', count: 1, why: SCROLLBAR_LEFTOVER, match: 'scrollbar-gutter: stable' },
  { file: 'static/css/feedback_devices.css', count: 1, why: SCROLLBAR_LEFTOVER, match: 'scrollbar-gutter: stable' },
  { file: 'static/css/voice_clone.css', count: 2, why: SCROLLBAR_LEFTOVER, match: 'scrollbar-gutter: stable' },
  { file: 'static/css/voice_identity.css', count: 2, why: SCROLLBAR_LEFTOVER, match: 'scrollbar-gutter: stable' },
  { file: 'static/css/live2d_parameter_editor.css', count: 2, why: SCROLLBAR_LEFTOVER,
    match: ['scrollbar-gutter: stable', '.l2d-category-tabs::-webkit-scrollbar'] },
  { file: 'static/css/jukebox_window.css', count: 5, why: SCROLLBAR_LEFTOVER,
    match: ['.jukebox-table-scroll::-webkit-scrollbar', 'scrollbar-width: thin', 'scrollbar-color: var(--nk-line-strong) transparent'] },
  { file: 'static/css/model_manager.css', count: 7, why: SCROLLBAR_LEFTOVER,
    match: ['.touch-config-content::-webkit-scrollbar', '.multiselect-options::-webkit-scrollbar', 'scrollbar-color: var(--nk-line-strong) transparent'] },
  { file: 'static/css/neko-page.css', count: 5, why: SCROLLBAR_LEFTOVER,
    match: ['body.nk-standalone-page ::-webkit-scrollbar', 'scrollbar-width: thin', 'scrollbar-color: var(--nk-line-strong) transparent'] },
  { file: 'static/css/survey-modal.css', count: 2, why: SCROLLBAR_LEFTOVER,
    match: ['scrollbar-width: thin', 'scrollbar-color: var(--nk-line-strong) transparent'] },
  { file: 'static/css/toast_window.css', count: 7, why: SCROLLBAR_LEFTOVER,
    match: ['.prominent-notice-body::-webkit-scrollbar', 'scrollbar-width: thin', 'scrollbar-color: var(--nk-line-strong) transparent', 'scrollbar-gutter: stable'] },
  { file: 'static/css/touch-config.css', count: 4, why: SCROLLBAR_LEFTOVER,
    match: ['scrollbar-width: thin', 'scrollbar-color: var(--tc-line-strong) transparent'] },
  { file: 'static/css/visit_persona_window.css', count: 7, why: SCROLLBAR_LEFTOVER,
    match: ['#visit-persona-window-root::-webkit-scrollbar', 'scrollbar-width: thin', 'scrollbar-color: var(--nk-line-strong) transparent', 'scrollbar-gutter: stable'] },
];
const problems = [];
const notes = [];
const report = (where, what) => problems.push(`${where}  ${what}`);

// ── 颜色解析 ────────────────────────────────────────────────
const COLOR = /#[0-9a-fA-F]{3,8}\b|\brgba?\([^)]*\)/g;
function parseColor(text) {
  let m;
  if ((m = /^#([0-9a-f]{3,8})$/i.exec(text))) {
    let h = m[1];
    if (h.length === 3 || h.length === 4) h = h.split('').map((c) => c + c).join('');
    const n = (i) => parseInt(h.slice(i, i + 2), 16);
    return { r: n(0), g: n(2), b: n(4), a: h.length === 8 ? n(6) / 255 : 1 };
  }
  if ((m = /^rgba?\(([^)]*)\)$/i.exec(text))) {
    const parts = m[1].replace(/\//g, ' ').split(/[\s,]+/).filter(Boolean).map((p) => (p.endsWith('%') ? parseFloat(p) / 100 : parseFloat(p)));
    if (parts.length < 3 || parts.some(Number.isNaN)) return null;
    return { r: parts[0], g: parts[1], b: parts[2], a: parts.length > 3 ? parts[3] : 1 };
  }
  return null;
}
function toLab({ r, g, b }) {
  const lin = (v) => { v /= 255; return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
  const [R, G, B] = [lin(r), lin(g), lin(b)];
  const f = (t) => (t > 0.008856 ? Math.cbrt(t) : 7.787 * t + 16 / 116);
  const x = f((0.4124 * R + 0.3576 * G + 0.1805 * B) / 0.95047);
  const y = f(0.2126 * R + 0.7152 * G + 0.0722 * B);
  const z = f((0.0193 * R + 0.1192 * G + 0.9505 * B) / 1.08883);
  return [116 * y - 16, 500 * (x - y), 200 * (y - z)];
}
const distance = (a, b) => { const [l1, a1, b1] = toLab(a); const [l2, a2, b2] = toLab(b); return Math.hypot(l1 - l2, a1 - a2, b1 - b2); };
const chroma = (c) => { const [, a, b] = toLab(c); return Math.hypot(a, b); };
const luminance = ({ r, g, b }) => { const lin = (v) => { v /= 255; return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); }; return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b); };
const contrast = (a, b) => { const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x); return (hi + 0.05) / (lo + 0.05); };

// ── 把样式表拆成一条条声明（带行号、带这条声明附近的注释） ──
function declarations(file) {
  const text = fs.readFileSync(file, 'utf8');
  const out = [];
  let buffer = '';
  let comments = '';
  let startLine = 1;
  let line = 1;
  let quote = '';   // 正在一段引号里时是那个引号：引号里的 /*、;、{、} 都只是字（content: "/*"）
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quote) {
      if (ch === '\n') line += 1;
      buffer += ch;
      if (ch === '\\' && i + 1 < text.length) { i += 1; buffer += text[i]; if (text[i] === '\n') line += 1; }
      else if (ch === quote) quote = '';
      continue;
    }
    // 引号外面的转义（选择器里的 .icon\"mark）：反斜杠连同后面那个字一起收下，那个引号不开字符串
    if (ch === '\\' && i + 1 < text.length) {
      if (!buffer.trim()) startLine = line;
      buffer += ch + text[i + 1];
      if (text[i + 1] === '\n') line += 1;
      i += 1;
      continue;
    }
    if (ch === '"' || ch === "'") {
      if (!buffer.trim()) startLine = line;
      quote = ch;
      buffer += ch;
      continue;
    }
    if (ch === '/' && text[i + 1] === '*') {
      const end = text.indexOf('*/', i + 2);
      const body = text.slice(i + 2, end < 0 ? text.length : end);
      comments += body;
      line += body.split('\n').length - 1;
      i = (end < 0 ? text.length : end + 1);
      continue;
    }
    if (ch === '\n') line += 1;
    if (ch === ';' || ch === '{' || ch === '}') {
      const decl = buffer.trim();
      // selector：这一段以 { 结尾，是选择器（或 @ 规则的开头），不是一条属性声明
      if (decl) out.push({ file, line: startLine, text: decl, comments, selector: ch === '{' });
      buffer = '';
      comments = '';
      startLine = line;
      continue;
    }
    if (!buffer.trim()) startLine = line;
    buffer += ch;
  }
  // 注释常常写在声明后面同一行：把下一条声明前面的注释也算给上一条
  for (let i = 0; i < out.length - 1; i++) out[i].after = out[i + 1].comments;
  return out;
}
const isDefinition = (decl) => /^--[a-z0-9-]+\s*:/i.test(decl.text);
const colorsIn = (decl) => (decl.text.replace(/url\([^)]*\)/g, '').match(COLOR) || []).map((raw) => ({ raw, value: parseColor(raw) })).filter((c) => c.value);
const rel = (file) => path.relative(ROOT, file).replace(/\\/g, '/');

// ── 1. 查源码 ──────────────────────────────────────────────
function lintSources() {
  // 基础色板：neko-ui.css 里所有变量定义用到的颜色，加上原美术图标上的颜色
  const palette = BRAND_ART.map(parseColor);
  declarations(BASE_CSS).filter(isDefinition).forEach((decl) => colorsIn(decl).forEach((c) => palette.push(c.value)));
  const nearest = (color) => Math.min(...palette.map((p) => distance(color, p)));

  for (const file of [BASE_CSS, ...PAGE_CSS]) {
    for (const decl of declarations(file)) {
      const justified = /色板外[:：]/.test(`${decl.comments} ${decl.after || ''}`);
      for (const c of colorsIn(decl)) {
        const where = `${rel(file)}:${decl.line}`;
        if (isDefinition(decl)) {
          // 页面自己定义的变量：颜色要在色板附近（基础色板那份文件本身就是色板，不查自己）
          if (file === BASE_CSS) continue;
          if (chroma(c.value) < 8) continue;                  // 黑白灰
          const d = nearest(c.value);
          if (d > NEAR && !justified) report(where, `变量里的颜色 ${c.raw} 离色板最近的颜色也差 ${d.toFixed(0)}（超过 ${NEAR}）：这是自己调出来的新颜色。换成色板里的，或在这一行写注释「色板外：理由」。｜${decl.text.slice(0, 70)}`);
          else if (d > NEAR) notes.push(`${where}  色板外的颜色 ${c.raw}（已写理由）`);
          continue;
        }
        // 变量定义以外：只放行黑白灰，和半透明的投影色
        if (chroma(c.value) < 8) continue;
        const shadowLike = /shadow|filter/.test(decl.text) && c.value.a <= 0.5;
        if (shadowLike) continue;
        if (!justified) report(where, `颜色 ${c.raw} 直接写在了样式里，没有走设计变量。｜${decl.text.slice(0, 70)}`);
      }
    }
  }
  for (const file of NEW_UI_JS) {
    fs.readFileSync(file, 'utf8').split('\n').forEach((line, index) => {
      const code = line.replace(/\/\/.*$/, '');
      (code.match(COLOR) || []).forEach((raw) => {
        const value = parseColor(raw);
        if (!value || chroma(value) < 8) return;
        report(`${rel(file)}:${index + 1}`, `脚本里写死了颜色 ${raw}，改用 var(--nk-*)。`);
      });
    });
  }
}

// 新界面的样式表里不写自带滚动条的样式：滚动条由样式库的浮动滚动条统一画（data-nk-scrollbar="float"，加载了样式库的页面自动生效）。
// 报：选择器里的 ::-webkit-scrollbar（含 -thumb、-track 这些）；scrollbar-color；scrollbar-width 除 none 以外的取值；
// scrollbar-gutter（浮动滚动条不占宽度，留槽只会留下一条空白）。藏掉自带的写 scrollbar-width: none，不报。
let scrollbarLeft = 0;
// 去掉一段 CSS 里的字符串，只留引号：和 declarations() 一样逐个字扫，引号外面的转义（.icon\"mark）原样留下、不开字符串，
// 引号里面的转义（"a\"b"）不结束字符串
function withoutStrings(text) {
  let out = '';
  let quote = '';
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quote) {
      if (ch === '\\') i += 1;
      else if (ch === quote) { out += ch; quote = ''; }
      continue;
    }
    if (ch === '\\') { out += ch + (text[i + 1] || ''); i += 1; continue; }
    if (ch === '"' || ch === "'") quote = ch;
    out += ch;
  }
  return out;
}
function lintScrollbars() {
  const SCROLLBAR_FIX = '滚动条由样式库的浮动滚动条统一画（data-nk-scrollbar="float"，加载了样式库的页面自动生效），页面不再写自己的；这一块不要滚动条的写 scrollbar-width: none（浮动滑块也不画）。';
  for (const file of PAGE_CSS) {
    for (const decl of declarations(file)) {
      const text = decl.text;
      let what = '';
      // 只看选择器：属性值里写着同样的字（content: "::-webkit-scrollbar"）不算
      if (decl.selector) {
        // 选择器里的字符串（[data-label="::-webkit-scrollbar"]）只是字，先去掉再认
        const bare = withoutStrings(text);
        if (!bare.startsWith('@') && /::-webkit-scrollbar/i.test(bare)) what = '选择器里有 ::-webkit-scrollbar';
      } else if (/^scrollbar-color\s*:/i.test(text)) what = 'scrollbar-color';
      else if (/^scrollbar-gutter\s*:/i.test(text)) what = 'scrollbar-gutter';
      else {
        const width = /^scrollbar-width\s*:\s*(.*)$/is.exec(text);
        if (width && width[1].replace(/!important/i, '').trim().toLowerCase() !== 'none') what = `scrollbar-width: ${width[1].trim()}`;
      }
      if (!what) continue;
      const where = `${rel(file)}:${decl.line}`;
      const excused = SCROLLBAR_EXCEPTIONS.find((entry) => entry.file === rel(file)
        && [].concat(entry.match).some((match) => (match instanceof RegExp ? match.test(text) : text.includes(match))));
      let over = '';
      if (excused) {
        excused.used = (excused.used || 0) + 1;
        if (excused.used <= excused.count) {
          notes.push(`${where}  自带滚动条的样式（已登记例外：${excused.why}）`);
          continue;
        }
        over = `这份文件登记的例外只有 ${excused.count} 处，这是多出来的；`;
      }
      const message = `自带滚动条的样式（${what}）：${over}${SCROLLBAR_FIX}｜${text.replace(/\s+/g, ' ').slice(0, 70)}`;
      if (SCROLLBAR_RULE_STRICT) report(where, message);
      else { notes.push(`${where}  ${message}`); scrollbarLeft += 1; }
    }
  }
  for (const entry of SCROLLBAR_EXCEPTIONS) {
    const used = Math.min(entry.used || 0, entry.count);
    if (used < entry.count) notes.push(`${entry.file}  滚动条例外登记了 ${entry.count} 处，现在只有 ${used} 处：把 count 改成 ${used}${used ? '' : '（就是去掉这一条）'}`);
  }
}

// ── 2. 查真页面 ────────────────────────────────────────────
// 真后端给不出来的状态（喵宇宙登录后有好友）用固定画面那份计划里的假数据
const MOCK = (() => { try { return JSON.parse(fs.readFileSync(path.join(__dirname, 'plan-selfcheck.json'), 'utf8')).find((item) => item.mock).mock; } catch (_) { return {}; } })();

async function lintPage(theme) {
  const { chromium } = require(path.join(ROOT, 'frontend/plugin-manager/node_modules/playwright'));
  const seedAll = JSON.parse(fs.readFileSync(path.join(__dirname, 'ls-seed.json'), 'utf8'));
  const browser = await chromium.launch({ channel: 'chrome', headless: true, args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--mute-audio'] });
  const ctx = await browser.newContext({ viewport: { width: 1600, height: 900 }, locale: 'zh-CN', colorScheme: theme });
  await ctx.addInitScript(([seedObj, isDark]) => {
    try {
      if (!sessionStorage.getItem('__seeded')) {
        for (const [k, v] of Object.entries(seedObj)) localStorage.setItem(k, v);
        localStorage.setItem('neko-dark-mode', isDark ? 'true' : 'false');
        sessionStorage.setItem('__seeded', '1');
      }
    } catch (_) {}
    window.open = () => ({ closed: false, focus() {}, close() {} });
  }, [seedAll, theme === 'dark']);
  const page = await ctx.newPage();
  await page.routeWebSocket(/.*/, () => {});
  await page.route('**/*', async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (req.method() === 'GET' && MOCK[url.pathname]) return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(MOCK[url.pathname]) });
    if (req.method() !== 'GET' && url.pathname.startsWith('/api/')) return route.fulfill({ status: 200, contentType: 'application/json', body: '{"success":true}' });
    if (url.pathname === '/test' && req.resourceType() === 'document') {
      const resp = await route.fetch();
      let body = await resp.text();
      body = body.replace(/<body class="([^"]*subtitle-web-host[^"]*)"(?![^>]*data-initial-chat-surface-mode)/, '<body class="$1" data-initial-chat-surface-mode="compact"');
      return route.fulfill({ response: resp, body });
    }
    return route.continue();
  });
  await page.goto('http://127.0.0.1:48911/test', { waitUntil: 'domcontentloaded', timeout: 30000 });
  await page.waitForTimeout(10000);
  const tag = theme === 'dark' ? '夜间' : '日间';
  const show = () => page.evaluate(() => { document.getElementById('live2d-floating-buttons').style.display = 'flex'; document.getElementById('live2d-lock-icon').style.display = 'block'; });

  // 每个带滚动提示的区域：提示出现时，真的有不少内容在下面吗？提示有没有把可滚动高度撑大？面板是不是被压矮了？
  const checkScrollers = async (label) => {
    const rows = await page.evaluate(() => Array.from(document.querySelectorAll('.nk-scrollhint')).map((hint) => {
      const scroller = hint.parentElement;
      if (!scroller || scroller.getBoundingClientRect().height < 4 || hint.closest('[data-nk-ghost]')) return null;
      const withHint = scroller.scrollHeight;
      hint.style.display = 'none';
      const withoutHint = scroller.scrollHeight;
      hint.style.display = '';
      // 所在的面板：往上找到第一个定了最大高度的元素
      let panel = scroller;
      while (panel && panel !== document.body && !panel.style.maxHeight) panel = panel.parentElement;
      const clamp = panel && panel !== document.body ? parseFloat(panel.style.maxHeight) : null;
      const rect = (panel && panel !== document.body ? panel : scroller).getBoundingClientRect();
      return {
        name: (scroller.className || scroller.id || scroller.tagName).toString().split(' ').slice(0, 2).join('.'),
        more: scroller.dataset.nkScrollMore,
        hidden: Math.round(scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop),
        inflated: withHint - withoutHint,
        roomBelow: Math.round(window.innerHeight - rect.bottom),
        clamp,
      };
    }).filter(Boolean));
    rows.forEach((row) => {
      const where = `${tag}·${label}·${row.name}`;
      if (row.inflated > 0) report(where, `滚动提示自己把可滚动的高度撑大了 ${row.inflated}px。`);
      if (row.more === 'true' && row.hidden < 12) report(where, `只藏了 ${row.hidden}px 就出了下三角，会盖住本来看得见的内容。`);
      // 藏起来的内容比面板下方的空地还少：面板本来放得下，是被压矮了
      if (row.hidden > 0 && row.hidden <= 24 && row.roomBelow > row.hidden + 16) report(where, `内容只差 ${row.hidden}px 就能显示全，面板下方还有 ${row.roomBelow}px 空地：面板被压矮了，不该出现滚动。`);
      else if (row.hidden > 24 && row.roomBelow > row.hidden + 16) notes.push(`${where}  藏了 ${row.hidden}px，面板下方还有 ${row.roomBelow}px 空地（面板有意限高的话可以不管）`);
    });
  };

  // 把这几个范围里每个看得见的元素的颜色都读出来：夜间（星辉）出现天蓝要报，日间（蓝白）出现金色要报。
  // 一个主题只有一个主色；出现另一个主题的主色，说明这里的颜色是写死的，或者引用了没有跟着主题换的变量。
  // 日间有意留着的金色和黄色：圆钮亮起时角上的星；状态点、警告色、滑块的增强区是有含义的颜色
  const DAY_GOLD_WORDS = ['presence', 'status', '-dot', 'warn', 'boost', 'badge', 'danger'];
  const dayGoldAllowed = (key) => key.includes('.nk-orb::before ') || DAY_GOLD_WORDS.some((word) => key.includes(word));
  const checkOffTheme = async (label, selectors) => {
    const hits = await page.evaluate(([sels, wantGold]) => {
      const parse = (text) => (String(text).match(/rgba?\([^)]*\)/g) || []).map((raw) => {
        const p = raw.replace(/rgba?\(|\)/g, '').replace(/\//g, ' ').split(/[\s,]+/).filter(Boolean).map(Number);
        return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1, raw };
      });
      const isSky = (c) => {
        if (!(c.a >= 0.15)) return false;
        const r = c.r / 255, g = c.g / 255, b = c.b / 255;
        const max = Math.max(r, g, b), min = Math.min(r, g, b), l = (max + min) / 2, d = max - min;
        if (d < 0.08) return false;
        const s = d / (1 - Math.abs(2 * l - 1));
        let h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
        h = (h * 60 + 360) % 360;
        // 金、黄：色相在橙黄和黄之间，够鲜
        if (wantGold) return h >= 30 && h <= 58 && s >= 0.45 && l >= 0.35 && l <= 0.92;
        // 天蓝：色相在青和天蓝之间，够鲜、不太暗。靛蓝的面板底（色相 230 上下）不算
        return h >= 183 && h <= 215 && s >= 0.4 && l >= 0.3 && l <= 0.92;
      };
      const found = new Map();
      const note = (node, pseudo, prop, color) => {
        const cls = (typeof node.className === 'string' ? node.className : (node.className && node.className.baseVal) || '').split(/\s+/).filter(Boolean).slice(0, 2).join('.');
        const key = `${node.tagName.toLowerCase()}${node.id ? '#' + node.id : ''}${cls ? '.' + cls : ''}${pseudo} ${prop}`;
        const entry = found.get(key) || { count: 0, color: color.raw, text: (node.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 12) };
        entry.count += 1;
        found.set(key, entry);
      };
      const seen = new Set();
      sels.forEach((sel) => document.querySelectorAll(sel).forEach((root) => {
        [root].concat(Array.from(root.querySelectorAll('*'))).forEach((node) => {
          // 头像、图片是内容（好友头像的底色是按名字算出来的），不算界面的颜色
          if (seen.has(node) || node.tagName === 'CANVAS' || node.tagName === 'IMG' || node.closest('[data-nk-ghost]') || /avatar/.test(String(node.className && node.className.baseVal !== undefined ? node.className.baseVal : node.className))) return;
          seen.add(node);
          const rect = node.getBoundingClientRect();
          if (rect.width < 1 || rect.height < 1) return;
          ['', '::before', '::after'].forEach((pseudo) => {
            const cs = getComputedStyle(node, pseudo || null);
            if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) return;
            if (pseudo && (cs.content === 'none' || cs.content === 'normal')) return;
            const check = (prop, value) => parse(value).filter(isSky).forEach((c) => note(node, pseudo, prop, c));
            check('底色', cs.backgroundColor);
            check('渐变', cs.backgroundImage);
            check('阴影或光圈', cs.boxShadow);
            ['Top', 'Right', 'Bottom', 'Left'].forEach((side) => { if (parseFloat(cs['border' + side + 'Width']) > 0 && cs['border' + side + 'Style'] !== 'none') check('描边', cs['border' + side + 'Color']); });
            if (cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0) check('外框', cs.outlineColor);
            const svg = node instanceof SVGElement;
            if (svg) { if (cs.stroke !== 'none') check('线条', cs.stroke); if (cs.fill !== 'none') check('填充', cs.fill); }
            // 文字颜色是继承的：只在这个元素自己有文字时算它的
            const ownText = !pseudo && Array.from(node.childNodes).some((n) => n.nodeType === 3 && n.textContent.trim());
            if (ownText || (pseudo && cs.content && cs.content !== '""')) check('文字', cs.color);
          });
        });
      }));
      return Array.from(found.entries()).map(([key, v]) => ({ key, ...v }));
    }, [selectors, theme !== 'dark']);
    if (theme === 'dark') {
      hits.forEach((hit) => report(`夜间·${label}`, `出现了天蓝 ${hit.color}：${hit.key}${hit.text ? '「' + hit.text + '」' : ''}${hit.count > 1 ? '（共 ' + hit.count + ' 处）' : ''}。夜间主色是金，这里没有跟着主题换。`));
    } else {
      hits.filter((hit) => !dayGoldAllowed(hit.key)).forEach((hit) => report(`日间·${label}`, `出现了金色 ${hit.color}：${hit.key}${hit.text ? '「' + hit.text + '」' : ''}${hit.count > 1 ? '（共 ' + hit.count + ' 处）' : ''}。日间不用金色，只有圆钮亮起时角上那颗小金星保留。`));
    }
  };
  // 字：面板里每一处文字，字体要是样式库那几款，字号要在七档里，字重不超过 500。
  // 各个面板要用同一套字的角色（规范 2.6），不能各写各的字体字号。
  const FONT_SIZES = [12, 13, 15, 17, 22, 30, 42];
  const checkFonts = async (label, selectors) => {
    const rows = await page.evaluate(([sels, sizes]) => {
      const root = getComputedStyle(document.documentElement);
      const first = (v) => String(v).split(',')[0].trim().replace(/["']/g, '');
      const allowed = ['--nk-font', '--nk-font-display', '--nk-font-num', '--nk-font-mono', '--nk-font-voice-hand', '--nk-font-voice-round'].map((name) => first(root.getPropertyValue(name))).filter(Boolean);
      const found = new Map();
      const seen = new Set();
      sels.forEach((sel) => document.querySelectorAll(sel).forEach((rootNode) => {
        [rootNode].concat(Array.from(rootNode.querySelectorAll('*'))).forEach((node) => {
          if (seen.has(node) || node.closest('[data-nk-ghost]') || node instanceof SVGElement) return;
          seen.add(node);
          const rect = node.getBoundingClientRect();
          if (rect.width < 1 || rect.height < 1) return;
          const text = Array.from(node.childNodes).filter((n) => n.nodeType === 3).map((n) => n.textContent).join('').trim();
          // 只有一个符号的（›、×、✓）是拿字当图标用，不算文字；头像里的首字也不算
          if (!text || /^[^\p{L}\p{N}]+$/u.test(text) || /avatar/.test(String(node.className))) return;
          const cs = getComputedStyle(node);
          if (cs.visibility === 'hidden' || Number(cs.opacity) === 0) return;
          const problems = [];
          const family = first(cs.fontFamily);
          if (!allowed.includes(family)) problems.push('字体是 ' + family);
          const size = parseFloat(cs.fontSize);
          if (!sizes.includes(size)) problems.push('字号 ' + size + 'px 不在七档里');
          if (Number(cs.fontWeight) > 500) problems.push('字重 ' + cs.fontWeight + ' 超过 500');
          if (!problems.length) return;
          const cls = String(node.className || node.tagName).split(/\s+/).filter(Boolean).slice(0, 2).join('.');
          const key = node.tagName.toLowerCase() + (cls ? '.' + cls : '') + '｜' + problems.join('，');
          const entry = found.get(key) || { count: 0, text: text.replace(/\s+/g, ' ').slice(0, 10) };
          entry.count += 1;
          found.set(key, entry);
        });
      }));
      return Array.from(found.entries()).map(([key, v]) => ({ key, ...v }));
    }, [selectors, FONT_SIZES]);
    rows.forEach((row) => report(`${tag}·${label}`, `字没用统一的那一套：${row.key}「${row.text}」${row.count > 1 ? '（共 ' + row.count + ' 处）' : ''}`));
  };
  // 键盘焦点框：平时看不到，按 Tab 才出现，所以单独查。每个面板挑几种能聚焦的元素，用调试协议强制成聚焦的样子。
  const cdp = await ctx.newCDPSession(page);
  await cdp.send('DOM.enable');
  await cdp.send('CSS.enable');
  const checkFocusRing = async (label, selectors) => {
    if (theme !== 'dark') return;
    const ids = await page.evaluate((sels) => {
      const seenKinds = new Set(); const out = [];
      sels.forEach((sel) => document.querySelectorAll(sel).forEach((root) => {
        root.querySelectorAll('button, input, a[href], [role="button"], [tabindex]:not([tabindex="-1"])').forEach((node) => {
          const rect = node.getBoundingClientRect();
          if (rect.width < 2 || rect.height < 2 || getComputedStyle(node).display === 'none') return;
          const kind = node.tagName + '.' + String(node.className).split(/\s+/)[0];
          if (seenKinds.has(kind) || out.length >= 8) return;
          seenKinds.add(kind);
          const id = 'focus-probe-' + out.length;
          node.setAttribute('data-focus-probe', id);
          out.push({ id, kind });
        });
      }));
      return out;
    }, selectors);
    const { root } = await cdp.send('DOM.getDocument', { depth: 0 });
    for (const item of ids) {
      const { nodeId } = await cdp.send('DOM.querySelector', { nodeId: root.nodeId, selector: `[data-focus-probe="${item.id}"]` });
      if (!nodeId) continue;
      await cdp.send('CSS.forcePseudoState', { nodeId, forcedPseudoClasses: ['focus', 'focus-visible'] });
      const ring = await page.evaluate((id) => {
        const node = document.querySelector(`[data-focus-probe="${id}"]`);
        const cs = getComputedStyle(node);
        const isSky = (text) => (String(text).match(/rgba?\([^)]*\)/g) || []).some((raw) => {
          const p = raw.replace(/rgba?\(|\)/g, '').replace(/\//g, ' ').split(/[\s,]+/).filter(Boolean).map(Number);
          const r = p[0] / 255, g = p[1] / 255, b = p[2] / 255, a = p.length > 3 ? p[3] : 1;
          const max = Math.max(r, g, b), min = Math.min(r, g, b), l = (max + min) / 2, d = max - min;
          if (a < 0.15 || d < 0.08) return false;
          const s = d / (1 - Math.abs(2 * l - 1));
          let h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
          h = (h * 60 + 360) % 360;
          return h >= 183 && h <= 215 && s >= 0.4 && l >= 0.3 && l <= 0.92;
        });
        const hit = [];
        if (cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0 && isSky(cs.outlineColor)) hit.push('外框 ' + cs.outlineColor);
        if (isSky(cs.boxShadow)) hit.push('光圈');
        node.removeAttribute('data-focus-probe');
        return hit;
      }, item.id);
      await cdp.send('CSS.forcePseudoState', { nodeId, forcedPseudoClasses: [] });
      if (ring.length) report(`夜间·${label}`, `键盘焦点框是天蓝的（${ring.join('、')}）：${item.kind}。夜间主色是金。`);
    }
  };
  const BAR = ['#live2d-floating-buttons > [data-nk-orb-wrap] > .nk-orb', '#live2d-floating-buttons .nk-orb-mini', '#live2d-floating-buttons [class*="-trigger-btn"]', '#live2d-lock-icon'];

  // 图标和它的底色对比够不够（图形类至少 3:1）
  const checkContrast = async (label, selector) => {
    const data = await page.evaluate((sel) => {
      const el = document.querySelector(sel);
      if (!el) return null;
      const face = el.querySelector('.nk-orb__face') || el;
      const cs = getComputedStyle(face);
      const stops = (cs.backgroundImage.match(/rgba?\([^)]*\)/g) || []);
      return { ink: getComputedStyle(el).color, fills: stops.length ? stops : [cs.backgroundColor] };
    }, selector);
    if (!data) return;
    const ink = parseColor(data.ink.replace(/\s+/g, ' '));
    const fills = data.fills.map((f) => parseColor(f)).filter((f) => f && f.a > 0.5);
    if (!ink || !fills.length) return;
    const worst = Math.min(...fills.map((f) => contrast(ink, f)));
    const line = `${tag}·${label}  图标和底色的对比 ${worst.toFixed(1)}:1`;
    // 低于 3:1 不一定要换颜色：先加粗、加投影。只提醒，不算错（为了对比度另调一个更深的颜色会跑出色板）
    if (worst < 3) notes.push(`${line}（低于 3:1：确认图标已经加粗或带投影，不要靠调深底色解决）`);
  };

  await show(); await page.waitForTimeout(1200);
  await checkContrast('圆钮平时', '#live2d-btn-settings');
  await checkOffTheme('圆钮栏平时', BAR);
  await page.evaluate(() => window.live2dManager.setButtonActive('mic', true)); await page.waitForTimeout(700);
  await show(); await page.waitForTimeout(300);
  await checkContrast('圆钮亮起', '#live2d-btn-mic');
  await checkOffTheme('圆钮栏通话中', BAR);
  await page.evaluate(() => window.live2dManager.setButtonActive('mic', false));
  await show();
  await page.evaluate(() => document.getElementById('live2d-btn-settings').click()); await page.waitForTimeout(1200);
  await checkScrollers('快捷面板');
  await checkOffTheme('快捷面板', ['#live2d-popup-settings', ...BAR]);
  await checkFonts('快捷面板', ['#live2d-popup-settings']);
  await checkFocusRing('快捷面板', ['#live2d-popup-settings', '#live2d-floating-buttons']);
  await page.evaluate(() => document.getElementById('live2d-btn-settings').click()); await page.waitForTimeout(600);
  await show();
  await page.evaluate(() => document.querySelector('.live2d-trigger-btn').click()); await page.waitForTimeout(1600);
  await checkScrollers('语音面板');
  await checkOffTheme('语音面板', ['#live2d-popup-mic', ...BAR]);
  await checkFonts('语音面板', ['#live2d-popup-mic']);
  await checkFocusRing('语音面板', ['#live2d-popup-mic']);
  const actions = await page.evaluate(() => Array.from(document.querySelectorAll('#live2d-popup-mic [data-neko-mic-main-action]')).map((b) => b.dataset.nekoMicMainAction));
  for (const action of actions) {
    await page.evaluate((a) => document.querySelector(`#live2d-popup-mic [data-neko-mic-main-action="${a}"]`).click(), action);
    await page.waitForTimeout(1000);
    await checkScrollers(`语音子窗 ${action}`);
    await checkOffTheme(`语音子窗 ${action}`, ['.neko-mic-subwindow', '#live2d-popup-mic']);
    await checkFonts(`语音子窗 ${action}`, ['.neko-mic-subwindow']);
    await checkFocusRing(`语音子窗 ${action}`, ['.neko-mic-subwindow']);
  }
  await page.evaluate(() => document.querySelector('.live2d-trigger-btn').click()); await page.waitForTimeout(600);
  // 喵宇宙（点星球圆钮打开）：有好友的状态，再点开在线状态的小菜单
  await show();
  await page.evaluate(() => window.nekoSocialHub.open()); await page.waitForTimeout(2600);
  await show(); await page.waitForTimeout(300);
  await checkOffTheme('喵宇宙', ['.neko-social-hub-panel', ...BAR]);
  await checkFonts('喵宇宙', ['.neko-social-hub-panel']);
  await checkFocusRing('喵宇宙', ['.neko-social-hub-panel']);
  const hubPlacement = await page.evaluate(() => { const p = document.querySelector('.neko-social-hub-panel').getBoundingClientRect(); const m = window.live2dManager.currentModel.getBounds(); const b = document.getElementById('live2d-btn-social'); return { overHer: p.right > m.left + m.width * 0.18 && p.left < m.right - m.width * 0.18, offScreen: p.left < 0 || p.top < 0 || p.right > innerWidth || p.bottom > innerHeight, lit: b.dataset.active === 'true' }; });
  if (hubPlacement.overHer) report(`${tag}·喵宇宙`, '面板压在她身上了，应该朝圆钮栏的外侧开。');
  if (hubPlacement.offScreen) report(`${tag}·喵宇宙`, '面板伸到屏幕外面了。');
  if (!hubPlacement.lit) report(`${tag}·喵宇宙`, '面板开着，打开它的星球圆钮没有亮起。');
  const hasToggle = await page.evaluate(() => { const t = document.querySelector('.neko-social-hub-presence-toggle'); if (t) t.click(); return !!t; });
  if (hasToggle) { await page.waitForTimeout(500); await checkOffTheme('喵宇宙·在线状态菜单', ['.neko-social-hub-presence-menu']); await checkFonts('喵宇宙·在线状态菜单', ['.neko-social-hub-presence-menu']); await page.keyboard.press('Escape'); }
  await page.evaluate(() => window.nekoSocialHub.close()); await page.waitForTimeout(500);
  for (const section of ['chat', 'voice', 'avatar', 'privacy', 'character', 'appearance', 'social', 'advanced', 'desktop']) {
    await page.evaluate((s) => { window.NekoAvatarMenu.openSettings(window.live2dManager, 'live2d', s); }, section);
    await page.waitForTimeout(700);
    await checkScrollers(`设置窗口 ${section}`);
    await checkOffTheme(`设置窗口 ${section}`, ['#neko-settings-window']);
    await checkFonts(`设置窗口 ${section}`, ['#neko-settings-window']);
    await checkFocusRing(`设置窗口 ${section}`, ['#neko-settings-window']);
  }
  await browser.close();
}

// ── 文案：名字下面那一行说明的写法（规范 2.9） ──────────────────────────────
// 说明末尾不加句号；一条说明只有一句（中间不出现句号）。说明用到哪些文案键：设置窗口脚本里所有 hintKey，加上下面这份名单（旧开关项直接拿提示当说明的、
// 语音面板里的）。新加了说明记得让它走 hintKey，或者把键补进名单。
const COPY_LOCALES = ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'ru', 'es', 'pt'];
const COPY_EXTRA_KEYS = [
  'settings.toggles.autoCatTooltip', 'settings.toggles.catAudioTooltip', 'settings.toggles.gravityCatTooltip',
  'avatarMenu.settings.advanced.lead', 'avatarMenu.settings.character.lead',
  'speaker.spatialAudioHint', 'microphone.noiseReductionHint', 'microphone.localAsrHint',
  'microphone.voiceResourceOptimizationHintOn', 'microphone.voiceResourceOptimizationHintOff', 'microphone.voiceRecognitionNativeCoreHint',
  'app.screenSource.browserPickerHint', 'app.screenSource.mobileCameraHint',
];
// 「桌面」「快捷键」「关于」三个分区的说明：文案键是拼出来的（前缀加名字加 Hint），源码里搜不全，
// 直接按文案文件里这三组下面名字以 Hint 结尾的键查
const COPY_HINT_GROUPS = ['avatarMenu.settings.desktop', 'avatarMenu.settings.hotkeys', 'avatarMenu.settings.about'];
function lintCopy() {
  const keys = new Set(COPY_EXTRA_KEYS);
  const marker = "hintKey: '";
  MENU_JS.forEach((name) => {
    const menu = fs.readFileSync(path.join(ROOT, name), 'utf8');
    for (let i = menu.indexOf(marker); i >= 0; i = menu.indexOf(marker, i + 1)) {
      const start = i + marker.length;
      keys.add(menu.slice(start, menu.indexOf("'", start)));
    }
  });
  const lookup = (obj, key) => key.split('.').reduce((node, part) => (node == null ? node : node[part]), obj);
  const reference = JSON.parse(fs.readFileSync(path.join(ROOT, 'static/locales', 'zh-CN.json'), 'utf8'));
  COPY_HINT_GROUPS.forEach((group) => {
    const node = lookup(reference, group);
    if (!node || typeof node !== 'object') return;
    Object.keys(node).forEach((name) => { if (name.endsWith('Hint') && typeof node[name] === 'string') keys.add(group + '.' + name); });
  });
  COPY_LOCALES.forEach((lang) => {
    const file = path.join(ROOT, 'static/locales', lang + '.json');
    const data = JSON.parse(fs.readFileSync(file, 'utf8'));
    keys.forEach((key) => {
      const value = lookup(data, key);
      if (typeof value !== 'string') { if (lang === 'zh-CN') report(`${lang} ${key}`, '说明用到的文案键不存在。'); return; }
      const text = value.trim();
      const last = text.slice(-1);
      if ((last === '。' || last === '｡' || last === '.') && !text.endsWith('...')) report(`${lang} ${key}`, `说明末尾不加句号：「${text}」`);
      // 产品名自己带点（N.E.K.O. 后面跟空格）不是一句话的结尾
      const body = text.slice(0, -1).split('N.E.K.O.').join('NEKO');
      const breaks = body.indexOf('。') >= 0 || body.split('. ').length > 1;
      if (breaks) report(`${lang} ${key}`, `一条说明只写一句，中间不出现句号：「${text}」`);
    });
  });
}

// ── 幽灵按钮位置检查（规范 4.2） ──────────────────────────────────────────
// 只有字的按钮（nk-btn--ghost）只出现在两种地方：
//   1. 取消、关闭、收起这类退出动作（或显式标 data-nk-ghost-exit）；
//   2. 窗口最上面标题那一条里的工具（.nk-page-header / .nk-titlebar）。
// 正文里的入口和工具不能用它，默认用 .nk-btn--secondary。
const GHOST_EXIT_RE = /\b(cancel|close|closer|dismiss|collapse|back|reset|skip|exit|later)\b/i;
const VOID_HTML_TAGS = new Set([
  'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr',
]);
function hasGhostExitSemantics(text) {
  if (!text) return false;
  const normalized = String(text)
    .replace(/([a-z])([A-Z])/g, '$1 $2')
    .replace(/[._:/-]+/g, ' ');
  return GHOST_EXIT_RE.test(normalized);
}
function listFiles(dir, ext, recursive = false) {
  if (!fs.existsSync(dir)) return [];
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (recursive && entry.name !== 'node_modules') out.push(...listFiles(full, ext, true));
      continue;
    }
    if (entry.name.endsWith(ext) && !entry.name.endsWith('.test.js') && !entry.name.endsWith('.test.cjs')) {
      out.push(full);
    }
  }
  return out;
}
function lintGhostButtons() {
  const htmlFiles = listFiles(path.join(ROOT, 'templates'), '.html');
  const tagRe = /<!--[\s\S]*?-->|<(\/?)([a-zA-Z][a-zA-Z0-9-]*)((?:[^>"']|"[^"]*"|'[^']*')*)(\/?)>/g;
  for (const file of htmlFiles) {
    const src = fs.readFileSync(file, 'utf8');
    const stack = [];
    let match;
    while ((match = tagRe.exec(src)) !== null) {
      if (match[0].startsWith('<!--')) continue;
      const isClose = match[1] === '/';
      const tagName = match[2].toLowerCase();
      const attrs = match[3] || '';
      const selfClose = match[4] === '/' || VOID_HTML_TAGS.has(tagName);
      if (isClose) {
        for (let i = stack.length - 1; i >= 0; i -= 1) {
          if (stack[i].tagName === tagName) {
            stack.length = i;
            break;
          }
        }
        continue;
      }
      const classMatch = /\bclass\s*=\s*(?:"([^"]*)"|'([^']*)')/i.exec(attrs);
      const classList = classMatch ? (classMatch[1] || classMatch[2] || '').split(/\s+/).filter(Boolean) : [];
      const inHeader = stack.some((item) => item.isHeader);
      const isHeader = classList.includes('nk-page-header') || classList.includes('nk-titlebar');
      if (classList.includes('nk-btn--ghost') && !inHeader && !isHeader) {
        const hasExplicitExit = /\bdata-nk-ghost-exit\b/i.test(attrs);
        const attrVals = [];
        const attrRe = /\b(?:id|class|data-i18n|data-action|name)\s*=\s*(?:"([^"]*)"|'([^']*)')/gi;
        let am;
        while ((am = attrRe.exec(attrs)) !== null) attrVals.push(am[1] || am[2] || '');
        if (!hasExplicitExit && !hasGhostExitSemantics(attrVals.join(' '))) {
          const lineNo = src.slice(0, match.index).split('\n').length;
          const idMatch = /\bid\s*=\s*(?:"([^"]*)"|'([^']*)')/i.exec(attrs);
          const label = idMatch ? `#${idMatch[1] || idMatch[2]}` : `<${tagName}>`;
          report(
            `${rel(file)}:${lineNo}`,
            `正文非退出按钮 ${label} 使用了 nk-btn--ghost；正文里的入口和工具默认用 nk-btn--secondary，幽灵按钮只给退出动作或 .nk-page-header 标题栏工具（见 4.2）。`
          );
        }
      }
      if (!selfClose) stack.push({ tagName, isHeader });
    }
  }

  const jsFiles = [
    ...listFiles(path.join(ROOT, 'static/js'), '.js', true),
    ...listFiles(path.join(ROOT, 'static/avatar'), '.js', true),
    path.join(ROOT, 'static/common_dialogs.js'),
  ].filter((f) => fs.existsSync(f));
  const ghostJsRe = /\bnk-btn--ghost\b|\bvariant\s*:\s*['"]ghost['"]/;
  const queryOnlyRe = /(?:classList\.(?:contains|remove)|\.matches\(|querySelector(?:All)?\()/;
  for (const file of jsFiles) {
    const lines = fs.readFileSync(file, 'utf8').split('\n');
    lines.forEach((rawLine, index) => {
      const code = rawLine.replace(/\/\/.*$/, '');
      if (!ghostJsRe.test(code) || queryOnlyRe.test(code)) return;
      const context = lines.slice(Math.max(0, index - 1), Math.min(lines.length, index + 2)).join(' ');
      const inHeaderCtx = /\bnk-(?:page-header|titlebar)\b/.test(context);
      const explicitExit = /\bdata-nk-ghost-exit\b/.test(context);
      if (!inHeaderCtx && !explicitExit && !hasGhostExitSemantics(context)) {
        report(
          `${rel(file)}:${index + 1}`,
          `脚本在正文非退出按钮上使用了幽灵按钮（nk-btn--ghost / variant: 'ghost'）；正文里的入口和工具默认用 nk-btn--secondary（见 4.2）。｜${code.trim().slice(0, 70)}`
        );
      }
    });
  }
}

(async () => {
  lintSources();
  lintScrollbars();
  lintGhostButtons();
  lintCopy();
  if (process.argv.includes('--page')) {
    const only = (process.argv.find((a) => a.startsWith('--theme=')) || '').split('=')[1];
    for (const theme of ['light', 'dark'].filter((x) => !only || x === only)) {
      try { await lintPage(theme); } catch (e) { report(`真页面（${theme}）`, '没查成：' + String(e).split('\n')[0]); }
    }
  }
  if (notes.length) { console.log('留意（不算错）：'); notes.forEach((n) => console.log('  · ' + n)); }
  if (scrollbarLeft) console.log(`\n自带滚动条样式还剩 ${scrollbarLeft} 处（只报数，不算错）`);
  if (problems.length) { console.log(`\n有问题 ${problems.length} 处：`); problems.forEach((p) => console.log('  ✗ ' + p)); process.exit(1); }
  console.log('\n没有查出问题。');
})();
