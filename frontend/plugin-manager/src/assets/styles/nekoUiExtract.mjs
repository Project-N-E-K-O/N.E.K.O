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

export const NEKO_UI_PAW_KEYFRAMES_SECTION = {
  id: 'paw-keyframes',
  start: '@keyframes nk-paw-stamp {',
  end: '/* 勾选格（NekoUI.createCheck）',
}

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
  ':where(.nk-btn,',
  '.nk-winbtn',
  '@property --nk-wash',
  '@keyframes nk-wash',
  '@keyframes nk-flare',
  '@keyframes nk-bloom',
  '@keyframes nk-star-blink',
  ':lang(en), :lang(ru), :lang(es), :lang(pt)',
]

export const REQUIRED_BLACKGOLD_TOKENS = [
  '[data-theme="dark"][data-nk-palette="blackgold"]',
  '--nk-lit-a: #ffe3a0',
  '--nk-primary-ink: #f5d488',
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
const PRUNED_MAIN_WINDOW_TOKEN_RES = [
  /^\s*--nk-paw-knob:[^\n]+$/gm,
  /^\s*--nk-font-voice-(?:hand|round):[^\n]+$/gm,
  /^\s*--nk-gold(?:-[a-z]+)?:\s*[^;\n]+;?/gm,
  /^\s*--nk-on-gold:[^\n]+$/gm,
  /--nk-(?:orb-edge|noise|boost|badge|bg-grad|highlight|on-primary|ease-bounce|ease-glint|t-shell|shell-fx|sheen-a|sheen-w|ears-fill|scrollhint-bg|glass-raise|card-raise|surface-1|fw-thin|track-wide|type-title(?:-track)?|type-label(?:-track)?|r-panel|lit-stroke|z-dock|z-toast|fs-3xl|ink-inverse|nudge-(?:fx|star-fx)|t-nudge):\s*[^;\n]+;/g,
  /^@property --nk-nudge-wash[^\n]*$/gm,
  /^@keyframes nk-sheen\s*\{[^\n]*$/gm,
  /@keyframes nk-(?:edge-ignite|nudge-[a-z]+)\s*\{[\s\S]*?\n\}/g,
  /\.nk details(?:\[open\])?::details-content\s*\{[\s\S]*?\n\}/g,
  /:root:not\(:has\(dialog\[open\][\s\S]*?\.nk-nudge[\s\S]*?\n\}/g,
  /\.nk-nudge:hover[\s\S]*?\n\}/g,
  /\.nk-swap-(?:leaving|enter)\s*\{[\s\S]*?\n\}/g,
]

function sliceSection(source, spec) {
  const startIndex = source.indexOf(spec.start)
  if (startIndex < 0) {
    throw new Error(
      `[neko-ui-core] Missing start anchor for section "${spec.id}": ${spec.start}`,
    )
  }
  const secondStart = source.indexOf(spec.start, startIndex + spec.start.length)
  if (secondStart >= 0) {
    throw new Error(
      `[neko-ui-core] Ambiguous start anchor for section "${spec.id}": matched multiple times`,
    )
  }
  if (spec.end === null) {
    return source.slice(startIndex)
  }
  const endIndex = source.indexOf(spec.end, startIndex + spec.start.length)
  if (endIndex < 0) {
    throw new Error(
      `[neko-ui-core] Missing end anchor for section "${spec.id}": ${spec.end}`,
    )
  }
  return source.slice(startIndex, endIndex)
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
  const parts = NEKO_UI_CORE_SECTIONS.map((spec) => sliceSection(sourceCss, spec))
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

  const forwardCompatTokens = rewritten.includes('--nk-tonal-hover-bg:')
    ? ''
    : `\n:root, [data-theme="light"] {\n` +
      `  --nk-type-page-title: var(--nk-fw-title) var(--nk-fs-xl) / 1.25 var(--nk-font-display);\n` +
      `  --nk-type-page-title-track: calc(var(--nk-ls, 1) * .06em);\n` +
      `  --nk-drop-shift: -8px;\n` +
      `  --nk-tonal-hover-bg: rgb(64 197 241 / .28);\n` +
      `  --nk-tonal-active-bg: rgb(64 197 241 / .34);\n` +
      `  --nk-tonal-hover-ink: var(--nk-ink-ice);\n` +
      `  --nk-tonal-active-ink: var(--nk-ink-ice);\n` +
      `  --nk-tonal-hover-filter: none;\n` +
      `  --nk-tonal-active-filter: none;\n` +
      `  --nk-danger-hover-bg: rgb(214 58 87 / .18);\n` +
      `  --nk-danger-active-bg: rgb(214 58 87 / .24);\n` +
      `  --nk-danger-hover-ink: color-mix(in srgb, var(--nk-danger) 80%, var(--nk-ink-ice));\n` +
      `  --nk-danger-active-ink: color-mix(in srgb, var(--nk-danger) 76%, var(--nk-ink-ice));\n` +
      `  --nk-danger-hover-filter: none;\n` +
      `  --nk-danger-active-filter: none;\n` +
      `}\n[data-theme="dark"] {\n` +
      `  --nk-drop-shift: -4px;\n` +
      `  --nk-tonal-hover-bg: rgb(255 208 116 / .22);\n` +
      `  --nk-tonal-active-bg: rgb(255 208 116 / .26);\n` +
      `  --nk-tonal-hover-ink: initial;\n` +
      `  --nk-tonal-active-ink: initial;\n` +
      `  --nk-tonal-hover-filter: var(--nk-hover);\n` +
      `  --nk-tonal-active-filter: var(--nk-hover);\n` +
      `  --nk-danger-hover-bg: rgb(255 143 163 / .18);\n` +
      `  --nk-danger-active-bg: rgb(255 143 163 / .20);\n` +
      `  --nk-danger-hover-ink: var(--nk-danger);\n` +
      `  --nk-danger-active-ink: var(--nk-danger);\n` +
      `  --nk-danger-hover-filter: var(--nk-hover);\n` +
      `  --nk-danger-active-filter: var(--nk-hover);\n` +
      `}\n`

  const finalCss = `${rewritten}${forwardCompatTokens}`

  if (finalCss.includes('../assets/ui/')) {
    throw new Error(
      '[neko-ui-core] Unresolved relative "../assets/ui/" URL remained after rewrite',
    )
  }

  for (const token of REQUIRED_CONTRACT_TOKENS) {
    if (!finalCss.includes(token)) {
      throw new Error(
        `[neko-ui-core] Extracted CSS is missing required contract symbol: ${token}`,
      )
    }
  }

  return finalCss
}

export function extractNekoUiBlackgold(sourceCss) {
  const block = pruneMainWindowOnly(sliceSection(sourceCss, NEKO_UI_BLACKGOLD_SECTION))
  const fallbackHoverVars = block.includes('--nk-tonal-hover-bg')
    ? ''
    : [
        '  --nk-tonal-hover-bg: rgb(240 192 98 / .22);',
        '  --nk-tonal-active-bg: rgb(240 192 98 / .26);',
        '  --nk-danger-hover-bg: rgb(255 154 144 / .18);',
        '  --nk-danger-active-bg: rgb(255 154 144 / .20);',
        '  --nk-danger-hover-ink: var(--nk-danger);',
        '  --nk-danger-active-ink: var(--nk-danger);',
      ].join('\n') + '\n'
  const result = `${block}\nhtml:root[data-theme="dark"][data-nk-palette="blackgold"] {\n  --nk-nav-edge: color-mix(in srgb, var(--nk-line-strong) 55%, transparent);\n${fallbackHoverVars}}\n`
  for (const token of REQUIRED_BLACKGOLD_TOKENS) {
    if (!result.includes(token)) {
      throw new Error(
        `[neko-ui-blackgold] Extracted CSS is missing required contract symbol: ${token}`,
      )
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
