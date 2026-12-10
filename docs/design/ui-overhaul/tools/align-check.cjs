// 门禁：同一行里并排的东西高低齐不齐。
//
// 例子：语音面板里「她的音量 [喇叭] …… 100%」那一行，按盒子居中时「100%」的基线比名字高 3.3px，喇叭比名字的墨迹中线高 1px。
// 原因是：一行里的东西都按「盒子的中线」对齐，而字的墨迹不在盒子正中，字号、字体一换偏得还不一样
// （韩文的字体偏得和中文相反）。眼睛看的是墨迹，不是盒子。
//
// 两条规矩（规范 docs/design/ui-overhaul/00-design-language.md 的 2.8 节）：
//   1. 一行里并排的两段字（名字和数值、名字和状态），基线要对齐。
//   2. 字旁边的图标、开关、滑块，中线要对着字的「大写字高的一半」（汉字、假名、谚文就是墨迹的正中）。
//
// 怎么量：
//   - 一行 = 最大的那个「里面的字都在同一行上」的元素。名字下面带一行说明的不算一行（右边的控件是对着两行的整体居中的）。
//   - 字的基线：在这段字前面临时塞一个零尺寸、对着基线的小方块，量它的位置，量完拿掉（不靠字体的参数去算：
//     字是用备用字体画出来的时候，参数是第一款字体的，算出来能差 4px，韩文的标题就是这样）。
//     字直接放在弹性、网格容器里的，先临时套一层再量；套了以后字的位置变了的，这一段不算数、计进「没量准」。
//   - 字的中线 = 基线往上半个参考字的墨迹高度；参考字按这段字的文种取（H、中、あ、한、Н），用页面上实际生效的字体量。
//   - 每一行拿字号最大的那段字当基准，别的字比基线，图标和控件比中线。
//   - 自己带框的按钮（有边线或底色的按钮、下拉框）在它所在的那一行里算一个控件，比的是它的框的中线；
//     框里面的字和图标另算一行，单独比。
//   - 档位（NekoUI.createTrack）另看横着的：每一档的名字，字的中线对着它的圆点（最多差 1px）；两头的名字宽到只能贴着控件的边时不算。
//     同一张卡里的几行档位，从右往左对应的每一列圆点都要在同一列上（最多差 1px，含最右圆点与同档数行的最左圆点）。
//
// 用法：node align-check.cjs            只查简体中文，一分钟
//       node align-check.cjs all        八种语言都查，提交前跑
//       node align-check.cjs ko,ru      查指定的几种
//       node align-check.cjs zh-CN -v   把每一行量到的数都打出来（调样式时用）
//       node align-check.cjs --pages    清点：把各个独立页面（API 设置、角色管理、记忆……）也量一遍，只报数、不算不通过。
//                                       这些页面还没按新规范改写，量出来用来估改写的工作量；可以带语言，比如 --pages en
//       node align-check.cjs --shell    量桌面端才有的那些行：注入一个假的桌面壳（见 probe.cjs），按独立设置窗口的建法
//                                       （没有她的管理器）把设置窗口的十一个分区各量一遍，连同展开的折叠组和「她不在桌面上」的样子。
//                                       可以带语言，比如 all --shell。不带这个开关时量的东西和以前一样，两种都要跑
// 什么时候跑：往一行里加了图标、按钮、数值；改了一行的字号、字体、对齐方式；加了新面板。
// 退出码：0 都齐；1 有不齐的；2 没跑完，或者没量准的字太多（这时结果不可信）。
//
// 借 probe.cjs 开页面（不建聊天连接、不改真实设置），后端要在 48911 上跑着。
const fs = require('fs');
const os = require('os');
const path = require('path');
const { spawnSync } = require('child_process');

const ALL = ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'ru', 'es', 'pt'];
const args = process.argv.slice(2);
const verbose = args.includes('-v');
const pagesMode = args.includes('--pages');
const shellMode = args.includes('--shell');
const arg = args.find((value) => !value.startsWith('-')) || 'zh-CN';
const langs = arg === 'all' ? ALL : arg.split(',');

const TEXT_LIMIT = 1;        // 两段字的基线最多差这么多（px）
const CENTER_LIMIT = 0.75;   // 图标、控件的中线离字的中线最多这么远（px）……
const CENTER_RATIO = 0.06;   // ……字大的时候放宽到字号的 6%（22px 的标题是 1.3px）：字越大，同样的 1px 越看不出来

// 在页面里跑。整个函数原样送进页面（不拼字符串，省得转义出错）
function inPageScan(rootSel, anyIcon, onlyBad) {
  const ctx = document.createElement('canvas').getContext('2d');
  const cache = new Map();
  const refOf = (text) => {
    for (const ch of text) {
      const c = ch.codePointAt(0);
      if (c >= 0x3040 && c <= 0x30ff) return 'あ';
      if (c >= 0xac00 && c <= 0xd7af) return '한';
      if (c >= 0x4e00 && c <= 0x9fff) return '中';
      if (c >= 0x0400 && c <= 0x04ff) return 'Н';
    }
    return 'H';
  };
  const inkOf = (style, ref) => {
    const font = [style.fontStyle, style.fontWeight, style.fontSize, style.fontFamily].join(' ');
    const key = font + '|' + ref;
    if (!cache.has(key)) {
      ctx.font = font;
      const m = ctx.measureText(ref);
      cache.set(key, { up: m.actualBoundingBoxAscent, down: m.actualBoundingBoxDescent });
    }
    return cache.get(key);
  };
  const shown = (el) => el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
  const roots = Array.from(document.querySelectorAll(rootSel)).filter(shown);
  const atoms = [];
  const check = { samples: 0, unsure: 0 };
  const makeProbe = () => {
    const probe = document.createElement('span');
    probe.style.cssText = 'display:inline-block;width:0;height:0;margin:0;padding:0;border:0;vertical-align:baseline';
    return probe;
  };
  const topOf = (node) => {
    const range = document.createRange();
    range.selectNodeContents(node);
    const rect = Array.from(range.getClientRects()).find((r) => r.width > 0.5 && r.height > 0.5);
    return rect ? rect.top : null;
  };
  // 这段字第一行的基线。量不准时返回 null
  const baselineOf = (node, parent, display) => {
    const probe = makeProbe();
    if (!display.includes('flex') && !display.includes('grid')) {
      parent.insertBefore(probe, node);
      const y = probe.getBoundingClientRect().bottom;
      probe.remove();
      return y;
    }
    // 字直接放在弹性、网格容器里：它自己是一个匿名的项，旁边塞东西会变成另一项。临时套一层再量
    const before = topOf(node);
    const wrap = document.createElement('span');
    parent.insertBefore(wrap, node);
    wrap.appendChild(probe);
    wrap.appendChild(node);
    const moved = Math.abs((topOf(node) || 0) - (before || 0)) > 0.1;
    const y = probe.getBoundingClientRect().bottom;
    parent.insertBefore(node, wrap);
    wrap.remove();
    return moved ? null : y;
  };
  roots.forEach((root) => {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const nodes = [];
    for (let node = walker.nextNode(); node; node = walker.nextNode()) nodes.push(node);
    nodes.forEach((node) => {
      const text = node.nodeValue.trim();
      const parent = node.parentElement;
      if (!text || !parent || parent.closest('script, style, option, select, textarea, [data-nk-align-skip]') || !shown(parent)) return;
      const style = getComputedStyle(parent);
      if (parseFloat(style.fontSize) < 9) return;
      const range = document.createRange();
      range.selectNodeContents(node);
      const rects = Array.from(range.getClientRects()).filter((r) => r.width > 0.5 && r.height > 0.5);
      if (!rects.length) return;
      const rect = rects[0];
      const lines = new Set(rects.map((r) => Math.round(r.top))).size;
      const ink = inkOf(style, refOf(text));
      const baseline = baselineOf(node, parent, style.display);
      check.samples += 1;
      if (baseline === null || baseline < rect.top || baseline > rect.bottom + 1) { check.unsure += 1; return; }
      atoms.push({
        kind: 'text', node: parent, name: text.slice(0, 20), lines,
        top: rect.top, bottom: rect.bottom, left: rect.left,
        baseline, mid: baseline - (ink.up - ink.down) / 2, size: parseFloat(style.fontSize)
      });
    });
    // 旧页面没有星辉的类名：anyIcon 为真时，凡是小的 svg、图片、勾选框、下拉框都算
    // 输入框、音量条、折叠组的小箭头只在桌面端的行里有（--shell）
    const picks = 'svg.nk-icon, .nk-pawmark, .nk-star, img, input.nk-switch, .nk-switch-shim, input[type=range], .nk-select, .nk-field--row, .nk-meter, .nk-disclosure__arrow' + (anyIcon ? ', svg, input[type=checkbox], input[type=radio], select' : '');
    root.querySelectorAll(picks).forEach((el) => {
      if (!shown(el) || el.closest('[data-nk-align-skip]') || (el.matches('svg') && el.parentElement.closest('svg'))) return;
      const r = el.getBoundingClientRect();
      if (r.width < 4 || r.height < 4 || r.height > 44) return;
      const control = el.matches('input, select, .nk-switch-shim, .nk-select, .nk-field--row, .nk-meter');
      const name = el.getAttribute('data-nk-icon') || (el.matches('.nk-select') ? '下拉框' : el.matches('.nk-field--row') ? '输入框' : el.matches('.nk-meter') ? '音量条' : el.matches('.nk-disclosure__arrow') ? '折叠箭头' : el.matches('input[type=range]') ? '滑块' : el.matches('.nk-switch, .nk-switch-shim') ? '开关' : el.matches('.nk-pawmark') ? '勾选框' : el.matches('.nk-star') ? '星' : el.tagName.toLowerCase());
      atoms.push({ kind: control ? 'control' : 'icon', node: el, name, top: r.top, bottom: r.bottom, left: r.left, mid: r.top + r.height / 2 });
    });
  });
  const overlap = (a, b) => (Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top)) / Math.min(a.bottom - a.top, b.bottom - b.top);
  // 自己带框的按钮：有边线或底色的按钮、链接、下拉框
  const clear = (color) => !color || color === 'transparent' || color.endsWith(', 0)') || color.endsWith('/ 0)');
  const boxedCache = new Map();
  const isBoxed = (el) => {
    if (!boxedCache.has(el)) {
      let boxed = false;
      if (el.matches('button, a, [role="button"], .nk-select')) {
        const style = getComputedStyle(el);
        const line = parseFloat(style.borderTopWidth) > 0 && style.borderTopStyle !== 'none' && !clear(style.borderTopColor);
        boxed = line || !clear(style.backgroundColor) || style.backgroundImage !== 'none';
      }
      boxedCache.set(el, boxed);
    }
    return boxedCache.get(el);
  };
  // 一行 = 最大的那个「里面的字都在同一行上」的元素
  const groups = [];
  const visit = (el) => {
    const inside = atoms.filter((a) => el.contains(a.node));
    if (inside.length < 2) return;
    // 这个元素里面那些带框的按钮：各算一个控件，里面的东西另算一行
    const boxes = new Map();
    const loose = [];
    inside.forEach((a) => {
      let box = null;
      for (let n = a.node; n && n !== el; n = n.parentElement) if (isBoxed(n)) box = n;
      if (!box) { loose.push(a); return; }
      if (!boxes.has(box)) {
        const r = box.getBoundingClientRect();
        boxes.set(box, { kind: 'control', node: box, name: '带框的按钮「' + (box.textContent || '').trim().slice(0, 12) + '」', top: r.top, bottom: r.bottom, left: r.left, mid: r.top + r.height / 2 });
      }
    });
    const texts = loose.filter((a) => a.kind === 'text');
    const oneLine = texts.length >= 1 && texts.every((a) => a.lines === 1 && texts.every((b) => overlap(a, b) >= 0.5));
    if (oneLine) {
      const row = loose.filter((a) => a.kind !== 'control' || !boxes.has(a.node)).concat(Array.from(boxes.values()).filter((box) => box.bottom - box.top <= 44));
      if (row.length >= 2) groups.push(row);
      boxes.forEach((_, box) => visit(box));
      return;
    }
    Array.from(el.children).forEach(visit);
  };
  roots.forEach(visit);
  const round = (value) => Math.round(value * 100) / 100;
  // 这段字在哪个元素里（标签、id、头两个类名），连它外面一层：报问题时好找
  const describe = (el) => {
    if (!el) return '';
    const cls = (typeof el.className === 'string' ? el.className : (el.className && el.className.baseVal) || '').split(' ').filter(Boolean).slice(0, 2).join('.');
    return el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') + (cls ? '.' + cls : '');
  };
  const rows = [];
  groups.forEach((inside) => {
    const texts = inside.filter((a) => a.kind === 'text');
    const main = texts.slice().sort((a, b) => b.size - a.size || a.left - b.left)[0];
    const items = inside.filter((a) => a !== main && overlap(a, main) >= 0.5).map((a) => (a.kind === 'text'
      ? { kind: 'text', name: a.name, size: a.size, off: round(a.baseline - main.baseline) }
      : { kind: a.kind, name: a.name, off: round(a.mid - main.mid) }));
    if (items.length) rows.push({ main: main.name, size: main.size, where: describe(main.node) + ' < ' + describe(main.node.parentElement), items });
  });
  // 档位（NekoUI.createTrack）横着的两件事：
  //   - 每一档的名字，字的中线对着它的圆点的中线。两头那两档的名字不许伸出控件：名字宽过「圆点到控件那一头的距离的两倍」时
  //     只能贴着控件的边，这时不算。圆点画在按钮的 ::after 上、在按钮正中，所以圆点的中线就是按钮的中线。
  //   - 同一张卡里的几行档位，从右往左对应的每一列圆点都在同一列上（最后一档对着右端，同档数行的第一档也必然在同一列）。
  const tracks = [];
  const cardTracks = new Map();
  roots.forEach((root) => root.querySelectorAll('.nk-track').forEach((track) => {
    if (!shown(track)) return;
    const stops = Array.from(track.querySelectorAll(':scope > button')).filter(shown);
    if (stops.length < 2) return;
    const edgeBox = (track.closest('.nk-setrow__ctl') || track).getBoundingClientRect();
    const left = stops[0].getBoundingClientRect().left;
    stops.forEach((stop, index) => {
      const label = stop.querySelector('span') || stop;
      const range = document.createRange();
      range.selectNodeContents(label);
      const rects = Array.from(range.getClientRects()).filter((r) => r.width > 0.5 && r.height > 0.5);
      if (!rects.length) return;
      const inkLeft = Math.min(...rects.map((r) => r.left));
      const inkRight = Math.max(...rects.map((r) => r.right));
      const width = inkRight - inkLeft;
      const b = stop.getBoundingClientRect();
      const dot = b.left + b.width / 2;
      const room = index === 0 ? 2 * (dot - left) : index === stops.length - 1 ? 2 * (edgeBox.right - dot) : Infinity;
      if (width > room + 1) return;   // 太宽，只能贴着控件的边
      tracks.push({ name: (label.textContent || '').trim().slice(0, 20), off: round((inkLeft + inkRight) / 2 - dot) });
    });
    const card = track.closest('.nk-groupcard');
    if (card && track.closest('.nk-setrow')) {
      const xsFromRight = stops.slice().reverse().map((stop) => {
        const rect = stop.getBoundingClientRect();
        return rect.left + rect.width / 2;
      });
      if (!cardTracks.has(card)) cardTracks.set(card, []);
      cardTracks.get(card).push({
        name: ((track.closest('.nk-setrow').querySelector('.nk-setrow__title') || {}).textContent || '').trim(),
        xsFromRight
      });
    }
  }));
  const trackEnds = [];
  cardTracks.forEach((list) => {
    if (list.length < 2) return;
    const maxCols = Math.max(...list.map((item) => item.xsFromRight.length));
    for (let col = 0; col < maxCols; col += 1) {
      const present = list.filter((item) => item.xsFromRight.length > col);
      if (present.length < 2) continue;
      const xs = present.map((item) => item.xsFromRight[col]);
      const spread = round(Math.max(...xs) - Math.min(...xs));
      trackEnds.push({ names: present.map((item) => item.name), colFromRight: col, spread });
    }
  });
  // 清点整页时行很多：只把不齐的带回去（onlyBad 是三个限度），连同总行数
  if (onlyBad) {
    const bad = (row, item) => Math.abs(item.off) > (item.kind === 'text' ? onlyBad.text : Math.max(onlyBad.center, row.size * onlyBad.ratio));
    const kept = rows.map((row) => ({ main: row.main, size: row.size, items: row.items.filter((item) => bad(row, item)) })).filter((row) => row.items.length);
    return { check, total: rows.length, rows: kept.slice(0, 40), more: Math.max(0, kept.length - 40) };
  }
  return { check, rows, tracks, trackEnds };
}
const scan = (rootSel, anyIcon, onlyBad) => `(${inPageScan.toString()})(${JSON.stringify(rootSel)}, ${anyIcon ? 'true' : 'false'}, ${JSON.stringify(onlyBad || null)})`;

// ── 清点独立页面（只报数）────────────────────────────────
// 首页用测试角色的那一个（面板都收着，量到的是圆钮栏和聊天条）；真实角色的首页和聊天窗不开
const PAGES = [
  ['首页（测试角色：圆钮栏、聊天条）', '/test', 9000, true],
  ['API 设置', '/api_key', 4000], ['角色管理', '/character_card_manager', 5000], ['模型管理', '/model_manager', 9000],
  ['记忆', '/memory_browser', 5000], ['声音克隆', '/voice_clone', 4000], ['声纹', '/voice_identity', 4000],
  ['云存档', '/cloudsave_manager', 4000], ['Live2D 表情', '/live2d_emotion_manager', 6000], ['VRM 表情', '/vrm_emotion_manager', 5000],
  ['MMD 表情', '/mmd_emotion_manager', 5000], ['Live2D 参数', '/live2d_parameter_editor', 6000], ['小剧场', '/theater', 5000],
  ['一起看', '/watch_together', 4000], ['喵宇宙（独立页）', '/social_hub', 5000], ['点歌', '/jukebox', 4000],
  ['点歌管理', '/jukebox/manager', 4000], ['卡面制作', '/card_maker', 5000], ['表情制作', '/emote_maker', 5000],
  ['互动道具编辑', '/avatar_tool_editor', 4000], ['字幕', '/subtitle', 3000], ['任务悬浮窗', '/agenthud', 3000],
  ['登录', '/cookies_login', 3000], ['串门人设', '/visit_persona', 3000], ['主题包', '/theme_packages', 4000],
];
if (pagesMode) {
  const lang = langs[0];
  const pagePlan = PAGES.map(([name, url, wait, compact]) => ({
    name: 'page', url: url + (url.includes('?') ? '&' : '?') + 'lang=' + lang, injectCompact: !!compact, theme: 'light', wait, viewport: [1600, 1100], locale: lang, localStorage: { i18nextLng: lang },
    steps: [{ eval: scan('body', true, { text: TEXT_LIMIT, center: CENTER_LIMIT, ratio: CENTER_RATIO }), print: `align|${lang}|${name}` }],
  }));
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'neko-align-pages-'));
  const file = path.join(dir, 'plan.json');
  fs.writeFileSync(file, JSON.stringify(pagePlan));
  const ran = spawnSync(process.execPath, [path.join(__dirname, 'probe.cjs'), path.join(dir, 'out'), file], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
  fs.rmSync(dir, { recursive: true, force: true });
  let pagesSeen = 0;
  let total = 0;
  const lines = [];
  ((ran.stdout || '') + (ran.stderr || '')).split(String.fromCharCode(10)).forEach((line) => {
    const text = line.trim();
    if (!text.startsWith('align|')) return;
    const cut = text.indexOf(': ');
    const name = text.slice(0, cut).split('|')[2];
    pagesSeen += 1;
    let result;
    try { result = JSON.parse(text.slice(cut + 2)); } catch (_) { lines.push(`  ${name}：行太多，结果被截断了，没数出来`); return; }
    let bad = 0;
    let worstOff = 0;
    const samples = [];
    result.rows.forEach((row) => row.items.forEach((item) => {
      const limit = item.kind === 'text' ? TEXT_LIMIT : Math.max(CENTER_LIMIT, row.size * CENTER_RATIO);
      if (Math.abs(item.off) <= limit) return;
      bad += 1;
      worstOff = Math.max(worstOff, Math.abs(item.off));
      if (samples.length < 2) samples.push(`「${row.main}」和${item.kind === 'text' ? `「${item.name}」基线` : `${item.name} 中线`}差 ${Math.abs(item.off)}px`);
    }));
    total += bad;
    lines.push(`  ${name}：${result.total} 行里 ${bad}${result.more ? ' 处以上' : ' 处'}不齐` + (bad ? `，最多差 ${worstOff}px，例如${samples.join('；')}` : ''));
  });
  console.log(`清点独立页面（${lang}，只报数）：看了 ${pagesSeen} / ${PAGES.length} 个页面，一共 ${total} 处不齐。`);
  lines.forEach((text) => console.log(text));
  process.exit(pagesSeen === PAGES.length ? 0 : 2);
}

const SHOW_BAR = "(() => { const bar = document.getElementById('live2d-floating-buttons'); if (bar) bar.style.display = 'flex'; const lock = document.getElementById('live2d-lock-icon'); if (lock) lock.style.display = 'block'; })()";
const TOGGLE_QUICK = "document.getElementById('live2d-btn-settings').click()";
const TOGGLE_VOICE = "document.querySelector('.live2d-trigger-btn').click()";
const subwindow = (key) => `document.querySelector('#live2d-popup-mic [data-neko-mic-main-action="${key}"]').click()`;
const openSettings = (section) => `window.NekoAvatarMenu.openSettings(window.live2dManager, 'live2d', '${section}') && 1`;
const CLOSE_SETTINGS = 'window.NekoAvatarMenu.closeSettings() || 1';
// 串门那张卡要发布开关开着才显示：这里只是把它露出来量版面，不改任何设置
const SHOW_VISIT = "document.querySelectorAll('[data-neko-visit-settings-entry]').forEach((node) => { node.style.display = ''; }) || 1";

// [名字, 打开的动作（依次做）, 量哪个元素, 看完以后的收尾]
const SURFACES = [
  ['快捷面板', [TOGGLE_QUICK], '.nk-quick', [TOGGLE_QUICK]],
  ['语音面板', [TOGGLE_VOICE], '#live2d-popup-mic', []],
  ['语音子窗：屏幕', [subwindow('screen')], '.neko-mic-subwindow', []],
  ['语音子窗：麦克风', [subwindow('device')], '.neko-mic-subwindow', []],
  ['语音子窗：播放设备', [subwindow('speaker-device')], '.neko-mic-subwindow', [TOGGLE_VOICE]],
  ['设置 · 对话（连同窗口的标题栏和导航）', [openSettings('chat')], '.nk-set', []],
  ['设置 · 语音', [openSettings('voice')], '.nk-set__section:not([hidden])', []],
  ['设置 · 形象', [openSettings('avatar')], '.nk-set__section:not([hidden])', []],
  ['设置 · 隐私', [openSettings('privacy')], '.nk-set__section:not([hidden])', []],
  ['设置 · 角色', [openSettings('character')], '.nk-set__section:not([hidden])', []],
  ['设置 · 外观', [openSettings('appearance')], '.nk-set__section:not([hidden])', []],
  ['设置 · 喵宇宙', [openSettings('social'), SHOW_VISIT], '.nk-set__section:not([hidden])', []],
  ['设置 · 进阶', [openSettings('advanced')], '.nk-set__section:not([hidden])', []],
  ['设置 · 桌面', [openSettings('desktop')], '.nk-set__section:not([hidden])', [CLOSE_SETTINGS]],
  ['喵宇宙面板', ['window.nekoSocialHub.open()'], '.neko-social-hub-panel', ['window.nekoSocialHub.close()']],
];

// ── 有壳的时候（--shell）────────────────────────────────
// 桌面端的设置是壳的一个独立窗口：没有她的管理器，值通过壳读写。这里在测试页上注入假壳、按那种建法打开（管理器传 null），
// 量的是同一套行。壳的状态用假壳的 patchSnapshot 改（只改这一页内存里的假快照，不碰任何真实设置）
const openShellSettings = (section) => `window.NekoAvatarMenu.openSettings(null, 'live2d', '${section}') && 1`;
const shellState = (partial) => `(() => { window.__nekoFakeShell.patchSnapshot(${JSON.stringify(partial)}).pushChange(); return 1; })()`;
// 折叠组里面还套着折叠组（自定义服务地址）：一层一层点开
const UNFOLD = "(() => { for (let round = 0; round < 3; round += 1) document.querySelectorAll('.nk-set__section:not([hidden]) .nk-disclosure__head[aria-expanded=false]').forEach((head) => head.click()); return 1; })()";
// 开屏动画选了自定义的动图、自定义比例：这时折叠组里的行最全
const CUSTOM_STARTUP = { startup: { selection: { source: 'custom' }, media: { asset: 'wave.gif', kind: 'image', width: 640, height: 480, animated: true }, layout: { aspectRatio: 'custom' } } };
const SECTION = '.nk-set__section:not([hidden])';
const SHELL_SURFACES = [
  ['设置（有壳）· 对话（连同窗口的标题栏和导航）', [openShellSettings('chat')], '.nk-set', []],
  ['设置（有壳）· 语音', [openShellSettings('voice')], SECTION, []],
  ['设置（有壳）· 形象', [openShellSettings('avatar')], SECTION, []],
  ['设置（有壳）· 隐私', [openShellSettings('privacy')], SECTION, []],
  ['设置（有壳）· 角色', [openShellSettings('character')], SECTION, []],
  ['设置（有壳）· 外观', [openShellSettings('appearance')], SECTION, []],
  ['设置（有壳）· 喵宇宙', [openShellSettings('social'), SHOW_VISIT], SECTION, []],
  ['设置（有壳）· 进阶', [openShellSettings('advanced')], SECTION, []],
  ['设置（有壳）· 桌面', [openShellSettings('desktop')], SECTION, []],
  ['设置（有壳）· 桌面，折叠组都展开', [shellState(CUSTOM_STARTUP), UNFOLD], SECTION, []],
  ['设置（有壳）· 快捷键', [openShellSettings('hotkeys')], SECTION, []],
  ['设置（有壳）· 关于', [openShellSettings('about')], SECTION, []],
  ['设置（有壳）· 形象，她不在桌面上', [shellState({ petPrefs: { available: false } }), openShellSettings('avatar')], SECTION, [shellState({ petPrefs: { available: true } }), CLOSE_SETTINGS]],
];
const surfaces = shellMode ? SHELL_SURFACES : SURFACES;

const plan = langs.map((lang) => {
  const steps = [{ eval: SHOW_BAR }, { wait: 900 }];
  surfaces.forEach(([name, open, root, after]) => {
    open.forEach((code) => { steps.push({ eval: code }, { wait: 1000 }); });
    const step = { eval: scan(root), print: `align|${lang}|${name}` };
    // 桌面分区展开以后行很多，默认的打印长度装不下
    if (shellMode) step.printLimit = 200000;
    steps.push(step);
    after.forEach((code) => { steps.push({ eval: code }, { wait: 700 }); });
    steps.push({ eval: SHOW_BAR });
  });
  const item = { name: 'day', url: `/test?lang=${lang}`, injectCompact: true, theme: 'light', wait: 10000, viewport: [1600, 1100], locale: lang, localStorage: { i18nextLng: lang }, steps };
  if (shellMode) item.shell = true;
  return item;
});

const work = fs.mkdtempSync(path.join(os.tmpdir(), 'neko-align-check-'));
const planFile = path.join(work, 'plan.json');
fs.writeFileSync(planFile, JSON.stringify(plan));
const run = spawnSync(process.execPath, [path.join(__dirname, 'probe.cjs'), path.join(work, 'out'), planFile], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
const output = (run.stdout || '') + (run.stderr || '');
fs.rmSync(work, { recursive: true, force: true });

let seen = 0;
let rowsSeen = 0;
let samples = 0;
let unsure = 0;
let trackStops = 0;
const problems = [];
const broken = [];
const signed = (value) => (value > 0 ? `低 ${value}` : `高 ${-value}`);
output.split('\n').forEach((line) => {
  const text = line.trim();
  if (text.startsWith('step ') && text.includes(' failed: ')) { broken.push(text.slice(0, 200)); return; }
  if (!text.startsWith('align|')) return;
  const cut = text.indexOf(': ');
  const [, lang, surface] = text.slice(0, cut).split('|');
  seen += 1;
  let result;
  try { result = JSON.parse(text.slice(cut + 2)); } catch (_) { broken.push(`${lang} ${surface}：结果读不出来（可能太长被截断了）`); return; }
  samples += result.check.samples;
  unsure += result.check.unsure;
  rowsSeen += result.rows.length;
  if (verbose) console.log(`== ${lang} · ${surface}`);
  result.rows.forEach((row) => {
    if (verbose) console.log(`   「${row.main}」${row.size}px [${row.where}]：` + row.items.map((item) => `${item.kind === 'text' ? `字「${item.name}」${item.size}px 基线` : `${item.name} 中线`}${item.off}`).join('；'));
    row.items.forEach((item) => {
      if (item.kind === 'text' && Math.abs(item.off) > TEXT_LIMIT) {
        problems.push(`${lang} · ${surface}：「${item.name}」（${item.size}px）的基线比「${row.main}」（${row.size}px）${signed(item.off)}px`);
      } else if (item.kind !== 'text' && Math.abs(item.off) > Math.max(CENTER_LIMIT, row.size * CENTER_RATIO)) {
        problems.push(`${lang} · ${surface}：「${row.main}」旁边的${item.kind === 'icon' ? '图标' : '控件'}（${item.name}）中线比字的中线${signed(item.off)}px`);
      }
    });
  });
  (result.tracks || []).forEach((item) => {
    trackStops += 1;
    if (verbose) console.log(`   档位名「${item.name}」的中线比圆点 ${item.off}`);
    if (Math.abs(item.off) > TEXT_LIMIT) problems.push(`${lang} · ${surface}：档位名「${item.name}」的中线比它的圆点偏${item.off > 0 ? '右' : '左'} ${Math.abs(item.off)}px`);
  });
  (result.trackEnds || []).forEach((item) => {
    const colLabel = item.colFromRight ? `右起第 ${item.colFromRight + 1} 档` : '最后一档';
    if (verbose) console.log(`   同一张卡里的档位行（${item.names.join('、')}）${colLabel}的圆点横着差 ${item.spread}px`);
    if (item.spread > TEXT_LIMIT) problems.push(`${lang} · ${surface}：同一张卡里的档位行（${item.names.join('、')}）${colLabel}的圆点不在一列上，差 ${item.spread}px`);
  });
});

output.split('\n').forEach((line) => { if (line.includes('FATAL shell: ')) broken.push(line.trim().slice(0, 200)); });
const expected = langs.length * surfaces.length;
if (seen !== expected || broken.length) {
  console.log(`没跑完：应该看 ${expected} 处，实际看了 ${seen} 处。`);
  broken.forEach((text) => console.log(`  ${text}`));
  if (!seen) console.log(output.split('\n').slice(-12).join('\n'));
  process.exit(2);
}
if (!samples || unsure > samples * 0.05) {
  console.log(`量了 ${samples} 段字，其中 ${unsure} 段没量准（超过半成），这次的结果不可信。`);
  process.exit(2);
}
if (!problems.length) {
  console.log(`看了 ${seen} 处、${rowsSeen} 行、${trackStops} 个档位名（${langs.join('、')}${shellMode ? '；有壳' : ''}），同一行里的字、图标、控件都是齐的，档位名都对着圆点。量了 ${samples} 段字，${unsure} 段没量准。`);
  process.exit(0);
}
// 同一句话在几种语言里都报了的，合成一条
const merged = new Map();
problems.forEach((text) => {
  const cut = text.indexOf(' · ');
  const key = text.slice(cut + 3);
  if (!merged.has(key)) merged.set(key, []);
  merged.get(key).push(text.slice(0, cut));
});
console.log(`不齐的有 ${problems.length} 处（看了 ${seen} 处、${rowsSeen} 行、${trackStops} 个档位名${shellMode ? '；有壳' : ''}）：`);
merged.forEach((where, key) => console.log(`  ✗ ${where.join('、')} · ${key}`));
process.exit(1);
