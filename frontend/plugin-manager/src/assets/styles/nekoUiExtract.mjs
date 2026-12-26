/**
 * Extract the shared "晴窗与星辉" (Sunlit Window & Starglow) CSS foundation
 * directly from the repository single source of truth (`static/css/neko-ui.css`).
 *
 * - `extractNekoUiCore`: 晴窗 + 星辉 design tokens, typography roles, spacing/radius/z-index
 *   scales, star-corner (shared with `.el-button--primary`), ink alignment helpers, `.nk-winbtn`,
 *   dual-theme motion primitives, and 8-locale `:lang()` typography (pruning main-window-only
 *   and standalone-page-only rules so cold-start CSS stays tightly bounded).
 * - `extractNekoUiBlackgold`: 黑金 (`blackgold`) palette overrides from the same source,
 *   loaded lazily via `virtual:neko-ui-blackgold.css` only when the user adopts `blackgold`.
 * - `extractNekoUiPaw`: `--nk-paw-mask`, `--nk-paw-shadow-mask`, and `@keyframes nk-paw-*`
 *   from the same source, loaded via `virtual:neko-ui-paw.css` alongside switch / checkbox /
 *   `.nk-pawmark` so routes without paw controls pay zero cold-start CSS overhead.
 * - `extractNekoUiAgency`: the library's buttons, her bubble and guide, the familiars' badges, the
 *   code and diff blocks and what the board draws, loaded via `virtual:neko-ui-agency.css` with the agency's pages (`/agency`) only.
 * - `extractNekoUiFloatbarScript`: the floating-scrollbar and hover-scroll sections of
 *   `static/neko-ui.js` (「浮动滚动条」and「悬停滚动」, up to「弹层的离场」), wrapped in its own strict IIFE and served as
 *   `virtual:neko-floatbar.js`. The console does not load the whole library, so it runs the
 *   very same code as the main app instead of a second copy that could drift.
 *
 * Fail-fast: any missing section anchor or required contract symbol throws
 * during Vite build/dev and unit tests so upstream edits never silently drop styles.
 */

export const NEKO_UI_CORE_SECTIONS = [
  {
    id: 'tokens',
    start: '/* ---------- 1. 设计变量 ---------- */',
    end: '/* ===== 黑金',
  },
  {
    id: 'base-helpers',
    start: ':where(.nk-btn,',
    end: '.nk-muted {',
  },
  {
    id: 'star-and-masks',
    start: '.nk-star--mark,',
    end: '/* ---------- 3. 面板 ---------- */',
  },
  {
    // 图标（.nk-icon）和入口图标（.nk-icon--entry 的剪纸 / 细线两层）。src/components/common/NekoIcon.vue 画的
    // svg 靠它们上样式。后面的「图标动效」（悬停、聚焦、按下时图标动一下）不在首屏：见 NEKO_UI_ICON_MOTION_SECTION。
    id: 'icons',
    start: '.nk-icon { width: 20px;',
    end: '/* ---------- 图标动效 ----------',
    keepRules: /\.nk-(?:icon|i-)/,
    // 尺寸档 nk-icon--sm / lg / xl 插件管理页不用（NekoIcon 有 size），省下首屏样式
    dropRules: /\.nk-sticker|\.nk-icon--(?:sm|lg|xl)\b/,
  },
  {
    id: 'starcorner',
    start: '/* ---------- 3.5 星角 ---------- */',
    end: '@keyframes nk-starcorner-in',
  },
  {
    id: 'capbox-align',
    start: '/* ---------- 同一行里的对齐 ----------',
    end: '.nk-textline {',
  },
  {
    id: 'winbtn',
    start: ':root .nk-winbtn {',
    end: '/* ---------- 8. 浮层 ---------- */',
  },
  {
    id: 'motion-keyframes',
    start: '@property --nk-wash',
    end: '/* 旧名字，别处还在引用',
  },
  {
    id: 'motion-lit',
    start: '.is-just-lit:not(.nk-track > button',
    end: '/* 面板的外壳出现时的那一层',
  },
  {
    id: 'motion-streak',
    start: '.nk-streak-enter::after {',
    end: '/* 一行放不下的文字',
  },
  {
    // 浮动滚动条：藏掉自带的滚动条、.nk-floatbar 的样子。画它的脚本是 virtual:neko-floatbar.js
    id: 'floatbar',
    start: '/* 浮动滚动条：自带的滚动条要占版面的宽度',
    end: '/* 没滚到底的提示',
  },
  {
    // 安静的文字入口（.nk-quietlink）：使魔首页标题那一条里去事务所的入口用它
    id: 'quietlink',
    start: '/* 安静的文字入口：',
    end: '/* 她和气泡：页面角落里的她',
  },
  {
    id: 'lang-fonts',
    start: '/* ---------- 10. 各语言的字体 ---------- */',
    end: null,
  },
]

export const NEKO_UI_BLACKGOLD_SECTION = {
  id: 'blackgold',
  start: '[data-theme="dark"][data-nk-palette="blackgold"] {',
  end: '/* ---------- 2. 基础 ---------- */',
}

// 图标动效：图标只在人碰到它所在的控件时动一下，所以这一节不进首屏样式，等第一次指针移动或按键时再加载
// （virtual:neko-ui-icon-motion.css，src/main.ts）。后面紧跟着贴纸（.nk-sticker）的样式，插件管理页的贴纸自己画，只留图标的规则。
export const NEKO_UI_ICON_MOTION_SECTION = {
  id: 'icon-motion',
  start: '/* ---------- 图标动效 ----------',
  end: '/* 页面底：不透明窗口自己画星空',
  keepRules: /\.nk-(?:icon|i-)/,
  dropRules: /\.nk-sticker/,
}

export const REQUIRED_ICON_MOTION_TOKENS = ['--nk-i-hot', '@keyframes nk-i-']

export const NEKO_UI_PAW_KEYFRAMES_SECTION = {
  id: 'paw-keyframes',
  start: '@keyframes nk-paw-stamp {',
  end: '/* 勾选格（NekoUI.createCheck）',
}

// The agency (src/agency/) is the only part of the console that draws the library's own buttons, her bubble, the
// familiars' badges and the board's rings and bars, so these sections ride with its pages (virtual:neko-ui-agency.css), not with the first screen.
export const NEKO_UI_AGENCY_SECTIONS = [
  { id: 'agency-buttons', start: '/* ---------- 4. 按钮 ---------- */', end: '/* 圆形图标按钮 */' },
  { id: 'agency-tabs', start: '/* 横向标签页 */', end: '/* 窗口标题栏 */' },
  { id: 'agency-status-dot', start: '.nk-status-dot {', end: '.nk-status-dot--primary {' },
  { id: 'agency-bubble', start: '/* 对话气泡（她在说话） */', end: '/* ---------- 8.5 动效 ----------' },
  { id: 'agency-shell-frames', start: '@keyframes nk-sheen {', end: '@keyframes nk-streak {' },
  { id: 'agency-edge-frames', start: '@keyframes nk-edge-ignite {', end: '@keyframes nk-edge-ignite-inset {' },
  { id: 'agency-shell', start: '/* 面板的外壳出现时的那一层', end: '.nk-streak-enter::after {' },
  { id: 'agency-surface', start: '/* 弹层的进场和离场：窗口、子窗', end: '@keyframes nk-surface-in' },
  { id: 'agency-chip', start: '/* 小胶囊标签 */', end: '/* 提示条 */' },
  { id: 'agency-statepill', start: '/* 状态胶囊：这一屏只回答一个问题', end: '/* 大方案卡：几条路里选一条' },
  { id: 'agency-screenhead-and-guide', start: '/* 屏标题那一行：一步一屏的页面里', end: '/* ---------- 9.9 ' },
  { id: 'agency-familiars-code-and-board', start: '/* ---------- 9.9 ', end: '/* ---------- 10. 各语言的字体' },
]

export const REQUIRED_AGENCY_TOKENS = [
  '--nk-cat-1:', '--nk-cat-5:', '--nk-code-word:', '--nk-code-note:', '--nk-font-voice-round:', '--nk-shell-fx: nk-sheen', '--nk-shell-fx: nk-edge-ignite', '.nk-shell-enter',
  '.nk-btn--primary', '.nk-guide__bubble', '.nk-fam__plate', '.nk-ktag--hollow', '.nk-code__body', '.nk-diff__line--add',
  '.nk-statepill__seal', '.nk-screenhead__title', '.nk-quietlink', '.nk-tabs > button', '--nk-heat-5:', '--nk-boost:', '.nk-ring', '.nk-gauge__pace', '.nk-split__part--main',
]

export const REQUIRED_CONTRACT_TOKENS = [
  '--nk-lit-a: #40c5f1',
  '--nk-primary-ink: #215f97',
  '--nk-danger: #b02240',
  '--nk-dot-ok:',
  '--nk-dot-warn:',
  '--nk-dot-off:',
  '--nk-z-popover:',
  '--nk-z-sheet:',
  '[data-theme="dark"]',
  '--nk-refract:',
  '--nk-star-mask:',
  '--nk-caret-mask:',
  '--nk-type-page-title:',
  '--nk-type-page-title-track:',
  '--nk-type-card:',
  '--nk-type-row:',
  '--nk-type-hint:',
  '--nk-drop-shift:',
  '--nk-tonal-hover-bg:',
  '--nk-danger-hover-bg:',
  '.nk-starcorner',
  '.nk-capbox',
  '.nk-selectable',
  ':where(.nk-btn,',
  '.nk-winbtn',
  '.nk-icon {',
  '.nk-icon--entry {',
  '.nk-i-cut .hs',
  '@property --nk-wash',
  '@keyframes nk-wash',
  '@keyframes nk-flare',
  '@keyframes nk-bloom',
  '@keyframes nk-star-blink',
  '[data-nk-scrollbar="float"]',
  '.nk-floatbar',
  ':root .nk-quietlink {',
  ':lang(en), :lang(ru), :lang(es), :lang(pt)',
  'font-family: "Neko Latin Quotes";',
  'font-family: "Neko Latin Quotes Serif";',
]

// The slice only uses DOM APIs and its own functions (nekoUiExtract.test.ts checks that no name
// from elsewhere in neko-ui.js leaks in). It holds two sections, each ending by installing itself:
// the floating scrollbars, then the hover scroll of text cut off by an ellipsis.
export const NEKO_UI_FLOATBAR_SCRIPT_SECTION = {
  id: 'floatbar-script',
  start: '// ── 浮动滚动条 ──',
  end: '// ── 弹层的离场 ──',
}

export const REQUIRED_FLOATBAR_SCRIPT_TOKENS = [
  'function installFloatbars()',
  "html.setAttribute('data-nk-scrollbar', 'float')",
  'installFloatbars();',
  'installHoverScroll();',
]

export const REQUIRED_BLACKGOLD_TOKENS = [
  '[data-theme="dark"][data-nk-palette="blackgold"]',
  '--nk-lit-a: #ffe3a0',
  '--nk-primary-ink: #f5d488',
  '--nk-tonal-hover-bg:',
  '--nk-danger-hover-bg:',
]

export const REQUIRED_PAW_TOKENS = [
  '--nk-paw-mask:',
  '--nk-paw-shadow-mask:',
  '@keyframes nk-paw-stamp',
  '@keyframes nk-paw-shade',
  '@keyframes nk-paw-press',
  '@keyframes nk-paw-lift',
]

const RELATIVE_UI_ASSET_RE = /url\(\s*(['"]?)\.\.\/assets\/ui\/([^)'"]+)\1\s*\)/g
const PAW_MASK_DECL_RE = /^\s*--nk-paw(?:-shadow)?-mask:[^\n]+$/gm

// Main-window-only / standalone-page-only / deprecated rules unused by plugin-manager.
// (`--nk-sheen-a`, `--nk-r-panel` and `--nk-type-label` are kept: the colony canvas on the home page uses them.)
const PRUNED_MAIN_WINDOW_TOKEN_RES = [
  /^\s*--nk-paw-knob:[^\n]+$/gm,
  /^\s*--nk-font-voice-(?:hand|round):[^\n]+$/gm,
  /^\s*--nk-gold(?:-[a-z]+)?:\s*[^;\n]+;?/gm,
  /^\s*--nk-on-gold:[^\n]+$/gm,
  /--nk-(?:orb-edge|noise|boost|badge|bg-grad|highlight|on-primary|ease-bounce|ease-glint|t-shell|shell-fx|sheen-w|ears-fill|scrollhint-bg|glass-raise|card-raise|surface-1|track-wide|type-title(?:-track)?|lit-stroke|z-dock|z-toast|fs-3xl|ink-inverse|nudge-(?:fx|star-fx)|t-nudge):\s*[^;\n]+;/g,
  // The chat window's ball of yarn and what hangs from it.
  /--nk-(?:t-)?(?:hang|yarn)(?:-[a-z-]+)?:\s*[^;\n]+;/g,
  // Its night look, the chart of stars.
  /--nk-chart(?:-[a-z-]+)?:\s*[^;\n]+;/g,
  /^@property --nk-nudge-wash[^\n]*$/gm,
  /^@keyframes nk-sheen\s*\{[^\n]*$/gm,
  /@keyframes nk-(?:edge-ignite|nudge-[a-z]+)\s*\{[\s\S]*?\n\}/g,
  /\.nk details(?:\[open\])?::details-content\s*\{[\s\S]*?\n\}/g,
  /:root:not\(:has\(dialog\[open\][\s\S]*?\.nk-nudge[\s\S]*?\n\}/g,
  /\.nk-nudge:hover[\s\S]*?\n\}/g,
  /\.nk-swap-(?:leaving|enter)\s*\{[\s\S]*?\n\}/g,
]

function sliceSection(source, spec, label = 'neko-ui-core') {
  const startIndex = source.indexOf(spec.start)
  if (startIndex < 0) {
    throw new Error(
      `[${label}] Missing start anchor for section "${spec.id}": ${spec.start}`,
    )
  }
  const secondStart = source.indexOf(spec.start, startIndex + spec.start.length)
  if (secondStart >= 0) {
    throw new Error(
      `[${label}] Ambiguous start anchor for section "${spec.id}": matched multiple times`,
    )
  }
  if (spec.end === null) {
    return source.slice(startIndex)
  }
  const endIndex = source.indexOf(spec.end, startIndex + spec.start.length)
  if (endIndex < 0) {
    throw new Error(
      `[${label}] Missing end anchor for section "${spec.id}": ${spec.end}`,
    )
  }
  return source.slice(startIndex, endIndex)
}

// 按顶层语句（规则、@media 块）过滤：只留整段文字里命中 keep、又不命中 drop 的。注释丢掉。
function keepTopLevelRules(css, keep, drop) {
  const kept = []
  let i = 0
  while (i < css.length) {
    if (/\s/.test(css[i])) { i += 1; continue }
    if (css.startsWith('/*', i)) {
      const close = css.indexOf('*/', i + 2)
      i = close < 0 ? css.length : close + 2
      continue
    }
    const open = css.indexOf('{', i)
    if (open < 0) break
    let depth = 0
    let j = open
    for (; j < css.length; j += 1) {
      if (css[j] === '{') depth += 1
      else if (css[j] === '}') {
        depth -= 1
        if (depth === 0) break
      }
    }
    const statement = css.slice(i, j + 1)
    const plain = statement.replace(/\/\*[\s\S]*?\*\//g, '')
    if (keep.test(plain) && !(drop && drop.test(plain))) kept.push(plain.trim())
    i = j + 1
  }
  return `${kept.join('\n')}\n`
}

function pruneMainWindowOnly(css) {
  let result = css
  for (const re of PRUNED_MAIN_WINDOW_TOKEN_RES) {
    result = result.replace(re, '')
  }
  return result
}

export function extractNekoUiCore(sourceCss, options = {}) {
  const assetPrefix = (options.assetPrefix ?? '@neko-ui-assets').replace(/\/+$/, '')
  const parts = NEKO_UI_CORE_SECTIONS.map((spec) => {
    const slice = sliceSection(sourceCss, spec)
    return spec.keepRules ? keepTopLevelRules(slice, spec.keepRules, spec.dropRules) : slice
  })
  const combined = pruneMainWindowOnly(parts.join('\n\n')).replace(PAW_MASK_DECL_RE, '')

  const rewritten = combined
    .replace(
      RELATIVE_UI_ASSET_RE,
      (_match, _quote, file) => `url("${assetPrefix}/${file}")`,
    )
    // LightningCSS synthesizes `-webkit-mask` from `mask`; strip manual duplicates
    // so built CSS never emits three copies of long mask declarations.
    .replace(/-webkit-mask\s*:[^;]+;\s*(?=mask\s*:)/g, '')
    // Share `.nk-starcorner` (including 星辉 3-spark burst) directly with primary Element Plus buttons.
    .replace(
      /:is\(\.nk-starcorner,\s*\.nk-btn--primary\)/g,
      ':is(.nk-starcorner, .nk-btn--primary, .el-button--primary)',
    )

  if (rewritten.includes('../assets/ui/')) {
    throw new Error(
      '[neko-ui-core] Unresolved relative "../assets/ui/" URL remained after rewrite',
    )
  }

  for (const token of REQUIRED_CONTRACT_TOKENS) {
    if (!rewritten.includes(token)) {
      throw new Error(
        `[neko-ui-core] Extracted CSS is missing required contract symbol: ${token}`,
      )
    }
  }

  return rewritten
}

export function extractNekoUiBlackgold(sourceCss) {
  const block = pruneMainWindowOnly(sliceSection(sourceCss, NEKO_UI_BLACKGOLD_SECTION))
  const result = `${block}\nhtml:root[data-theme="dark"][data-nk-palette="blackgold"] {\n  --nk-nav-edge: color-mix(in srgb, var(--nk-line-strong) 55%, transparent);\n}\n`
  for (const token of REQUIRED_BLACKGOLD_TOKENS) {
    if (!result.includes(token)) {
      throw new Error(
        `[neko-ui-blackgold] Extracted CSS is missing required contract symbol: ${token}`,
      )
    }
  }
  return result
}

export function extractNekoUiIconMotion(sourceCss) {
  const spec = NEKO_UI_ICON_MOTION_SECTION
  const result = keepTopLevelRules(sliceSection(sourceCss, spec, 'neko-ui-icon-motion'), spec.keepRules, spec.dropRules)
  for (const token of REQUIRED_ICON_MOTION_TOKENS) {
    if (!result.includes(token)) {
      throw new Error(`[neko-ui-icon-motion] Extracted CSS is missing required contract symbol: ${token}`)
    }
  }
  return result
}

export function extractNekoUiAgency(sourceCss) {
  const parts = NEKO_UI_AGENCY_SECTIONS.map((spec) => sliceSection(sourceCss, spec, 'neko-ui-agency'))
  // Variables the core slice leaves out because nothing else in the console uses them: her round hand (for every
  // language), how a panel's shell comes in, and the colour of what is running out.
  const own = [...sourceCss.matchAll(/^(:root|\[data-theme="dark"\]|:lang\()([^{}]*)\{/gm)].flatMap((head) => {
    const from = head.index + head[0].length
    const body = sourceCss.slice(from, sourceCss.indexOf('\n}', from))
    const picked = body.match(/--nk-(?:font-voice-round|t-shell|shell-fx|sheen-w|boost):[^;]+;/g)
    return picked ? [`${head[0]} ${picked.join(' ')} }`] : []
  })
  const result = [...own, ...parts].join('\n\n').replace(/-webkit-mask\s*:[^;]+;\s*(?=mask\s*:)/g, '')
  for (const token of REQUIRED_AGENCY_TOKENS) {
    if (!result.includes(token)) {
      throw new Error(`[neko-ui-agency] Extracted CSS is missing required contract symbol: ${token}`)
    }
  }
  return result
}

export function extractNekoUiPaw(sourceCss) {
  const maskSection = sliceSection(sourceCss, {
    id: 'paw-masks',
    start: '.nk-star--mark,',
    end: '/* ---------- 3. 面板 ---------- */',
  })
  const maskDecls = maskSection.match(PAW_MASK_DECL_RE)
  if (!maskDecls || maskDecls.length < 2) {
    throw new Error('[neko-ui-paw] Missing --nk-paw-mask / --nk-paw-shadow-mask declarations')
  }
  const keyframes = sliceSection(sourceCss, NEKO_UI_PAW_KEYFRAMES_SECTION)
  const result = `:root {\n${maskDecls.join('\n')}\n}\n\n${keyframes}`
  for (const token of REQUIRED_PAW_TOKENS) {
    if (!result.includes(token)) {
      throw new Error(
        `[neko-ui-paw] Extracted CSS is missing required contract symbol: ${token}`,
      )
    }
  }
  return result
}

export function extractNekoUiFloatbarScript(sourceJs) {
  const body = sliceSection(sourceJs, NEKO_UI_FLOATBAR_SCRIPT_SECTION, 'neko-floatbar')
  for (const token of REQUIRED_FLOATBAR_SCRIPT_TOKENS) {
    if (!body.includes(token)) {
      throw new Error(`[neko-floatbar] Extracted script is missing required symbol: ${token}`)
    }
  }
  return (
    '// Sliced from static/neko-ui.js (「浮动滚动条」「悬停滚动」) at build time: edit it there, not here.\n' +
    `(function () {\n'use strict';\n\n${body}})();\n`
  )
}
