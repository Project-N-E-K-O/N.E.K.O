// @vitest-environment happy-dom
// happy-dom: the floating scrollbar script below runs once on a page of its own.
import { readdirSync, readFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { Linter } from 'eslint'
import { afterEach, describe, expect, it } from 'vitest'
import nekoUiScript from '../../../../../static/neko-ui.js?raw'
import {
  extractNekoUiAgency,
  extractNekoUiBlackgold,
  extractNekoUiCore,
  extractNekoUiFloatbarScript,
  extractNekoUiIconMotion,
  extractNekoUiPaw,
  NEKO_UI_FLOATBAR_SCRIPT_SECTION,
  REQUIRED_AGENCY_TOKENS,
  REQUIRED_BLACKGOLD_TOKENS,
  REQUIRED_CONTRACT_TOKENS,
  REQUIRED_ICON_MOTION_TOKENS,
  REQUIRED_PAW_TOKENS,
} from './nekoUiExtract.mjs'

// Paths from this file's own path: under happy-dom the global URL is the DOM one, not Node's.
const HERE = dirname(fileURLToPath(import.meta.url))
const NEKO_UI_CSS_PATH = resolve(HERE, '../../../../../static/css/neko-ui.css')

describe('extractNekoUiCore', () => {
  const source = readFileSync(NEKO_UI_CSS_PATH, 'utf8')

  it('extracts all required design tokens, surfaces, star masks, motion, and lang rules from main neko-ui.css', () => {
    const extracted = extractNekoUiCore(source)

    for (const token of REQUIRED_CONTRACT_TOKENS) {
      expect(extracted).toContain(token)
    }
    expect(extracted).toContain('url("@neko-ui-assets/refract-day.webp")')
    expect(extracted).not.toContain('../assets/ui/')
    expect(extracted).not.toContain('[data-nk-palette="blackgold"]')
    expect(extracted).not.toContain('--nk-paw-mask:')
  })

  it('has every colour and size the agency draws with in one of the two sheets it is drawn from', () => {
    const [core, agency] = [extractNekoUiCore(source), extractNekoUiAgency(source)]
    const defined = new Set([...`${core}${agency}`.matchAll(/(--nk-[\w-]+)\s*:/g)].map(([, name]) => name))
    // (One that is used with something to fall back on may be missing. Her handwriting is left out on purpose: in the console she writes the round hand.)
    const used = [...agency.replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/var\((--nk-[\w-]+)\)/g)].map(([, name]) => name)
    expect([...new Set(used)].filter((name) => !defined.has(name))).toEqual(['--nk-font-voice-hand'])
  })
  it('slices what only the agency draws into a sheet of its own, and keeps it off the first screen', () => {
    const agency = extractNekoUiAgency(source)
    for (const token of REQUIRED_AGENCY_TOKENS) expect(agency).toContain(token)
    expect((agency.match(/\{/g) ?? []).length).toBe((agency.match(/\}/g) ?? []).length)
    // Every language has her round hand, both themes their own colors.
    expect(agency).toMatch(/:lang\(ko\) \{ --nk-font-voice-round:/)
    expect(agency.match(/--nk-cat-1:/g)).toHaveLength(2)
    const core = extractNekoUiCore(source)
    expect(core).toContain('.nk-quietlink--sm')
    // The chat window's yarn ball is no part of the console, wherever its variables stand.
    expect(core).not.toMatch(/--nk-(?:t-)?(?:hang|yarn)/)
    // Nor is its night look, the chart of stars.
    expect(core).not.toContain('--nk-chart')
    for (const only of ['--nk-cat-1:', '.nk-fam', '.nk-ktag', '.nk-diff', '.nk-guide', '--nk-font-voice-round']) expect(core).not.toContain(only)
  })

  it('extracts blackgold overrides cleanly for on-demand loading', () => {
    const blackgold = extractNekoUiBlackgold(source)
    for (const token of REQUIRED_BLACKGOLD_TOKENS) {
      expect(blackgold).toContain(token)
    }
    expect(blackgold).toContain('--nk-nav-edge:')
  })

  it('extracts paw masks and stamp/lift keyframes cleanly for paw controls', () => {
    const paw = extractNekoUiPaw(source)
    for (const token of REQUIRED_PAW_TOKENS) {
      expect(paw).toContain(token)
    }
  })

  it('keeps the icon motion off the first screen, in a sheet of its own with only icon rules', () => {
    const core = extractNekoUiCore(source)
    const motion = extractNekoUiIconMotion(source)
    for (const token of REQUIRED_ICON_MOTION_TOKENS) {
      expect(motion).toContain(token)
      expect(core).not.toContain(token)
    }
    // the icons at rest stay on the first screen
    expect(core).toContain('.nk-icon--entry .nk-i-cut')
    expect(motion).not.toContain('.nk-sticker')
    expect(motion).not.toContain('.nk-page')
    expect(core).not.toContain('.nk-sticker')
  })

  it('prunes main-window-only sections that belong outside plugin-manager', () => {
    const extracted = extractNekoUiCore(source)
    expect(extracted).not.toContain('.nk-orb {')
    expect(extracted).not.toContain('.nk-slider::-webkit-slider-thumb')
    expect(extracted).not.toContain('.nk-rail {')
    expect(extracted).not.toContain('@keyframes nk-sheen')
    expect(extracted).toContain('@keyframes nk-bloom')
  })

  it('throws fail-fast if a required upstream section anchor is removed', () => {
    const broken = source.replace('/* ---------- 3.5 星角 ---------- */', '')
    expect(() => extractNekoUiCore(broken)).toThrow(/Missing start anchor for section "starcorner"/)
  })

  it('extracts the floating scrollbar rules, whose variables the core tokens all define', () => {
    const extracted = extractNekoUiCore(source)
    const start = extracted.indexOf('/* 浮动滚动条：')
    const end = extracted.indexOf('/* ---------- 10. 各语言的字体 ---------- */')
    expect(start).toBeGreaterThan(0)
    const floatbar = extracted.slice(start, end)
    expect(floatbar).toContain('html[data-nk-scrollbar="float"] { scrollbar-width: none !important; }')
    expect(floatbar).toContain('.nk-floatbar__thumb {')
    expect(floatbar).toContain('.nk-floatbar.is-on .nk-floatbar__thumb:hover')
    expect(floatbar).not.toContain('没滚到底的提示')
    // --nk-floatbar-ink / -hot are copied onto the bar by the script; every other variable
    // must come from the extracted tokens, or the thumb silently falls back to nothing.
    const used = new Set(
      [...floatbar.matchAll(/var\((--nk-[a-z0-9-]+)/g)]
        .map((match) => match[1]!)
        .filter((name) => !name.startsWith('--nk-floatbar-')),
    )
    for (const name of ['--nk-ink-2', '--nk-hover-ink', '--nk-r-pill', '--nk-t-base', '--nk-ease']) {
      expect(used).toContain(name)
    }
    for (const name of used) expect(extracted, name).toContain(`${name}:`)
  })

  it('throws fail-fast if the floating scrollbar section loses its end anchor', () => {
    const broken = source.replace('/* 没滚到底的提示', '/* 滚动提示')
    expect(() => extractNekoUiCore(broken)).toThrow(/Missing end anchor for section "floatbar"/)
  })

  it('throws fail-fast if a required contract token is missing', () => {
    const broken = source.replace('--nk-primary-ink: #215f97', '--nk-primary-ink: #000000')
    expect(() => extractNekoUiCore(broken)).toThrow(/missing required contract symbol/)
  })

  it('prunes standalone-only nudge, swap, and details-content rules from upstream neko-ui.css', () => {
    const extracted = extractNekoUiCore(source)
    expect(extracted).not.toContain('details::details-content')
    expect(extracted).not.toContain('@keyframes nk-nudge-wash')
    expect(extracted).not.toContain('.nk-swap-enter')
    expect(extracted.match(/--nk-tonal-hover-bg:/g)?.length).toBe(2)
  })

  it('extracts blackgold hover/active variables directly from upstream without duplication', () => {
    const blackgold = extractNekoUiBlackgold(source)
    expect(blackgold.match(/--nk-tonal-hover-bg:/g)?.length).toBe(1)
    expect(blackgold.match(/--nk-danger-hover-bg:/g)?.length).toBe(1)
  })
})

// ── The floating scrollbar script (static/neko-ui.js「浮动滚动条」, served as virtual:neko-floatbar.js) ──

const START = NEKO_UI_FLOATBAR_SCRIPT_SECTION.start
const END = NEKO_UI_FLOATBAR_SCRIPT_SECTION.end!

// Every name the code uses without declaring it (what no-undef reports with no globals configured).
function freeNames(code: string) {
  const messages = new Linter({ configType: 'flat' }).verify(code, [
    {
      languageOptions: { ecmaVersion: 'latest', sourceType: 'script' },
      rules: { 'no-undef': 'error' },
    },
  ])
  expect(messages.filter((message) => message.ruleId !== 'no-undef')).toEqual([])
  return [
    ...new Set(messages.map((message) => /'(.+)' is not defined/.exec(message.message)![1]!)),
  ].sort()
}

// Run it the way the page does: a classic script reading document, window, getComputedStyle… as globals.
function run(script: string) {
  new Function(script)()
}

afterEach(() => {
  document.documentElement.removeAttribute('data-nk-scrollbar')
})

describe('extractNekoUiFloatbarScript', () => {
  it('slices the floating scrollbar section into a strict function of its own', () => {
    const script = extractNekoUiFloatbarScript(nekoUiScript)
    expect(script).toContain("'use strict';")
    expect(script).toContain(START)
    expect(script).toContain('function installFloatbars()')
    expect(script.trimEnd().endsWith('})();')).toBe(true)
    expect(script).not.toContain(END)
    expect(script).not.toContain('window.NekoUI')
  })

  it('uses nothing from the rest of neko-ui.js, only the page and its own functions', () => {
    const free = freeNames(extractNekoUiFloatbarScript(nekoUiScript))
    expect(free).toContain('document')
    expect(free).toContain('getComputedStyle')
    // Names neko-ui.js declares outside this section: the console never loads them.
    const start = nekoUiScript.indexOf(START)
    const rest = nekoUiScript.slice(0, start) + nekoUiScript.slice(nekoUiScript.indexOf(END, start))
    const elsewhere = new Set(
      [...rest.matchAll(/\b(?:function|const|let|var|class)\s+([A-Za-z_$][\w$]*)/g)].map(
        (match) => match[1]!,
      ),
    )
    expect(free.filter((name) => elsewhere.has(name))).toEqual([])
    expect(free.filter((name) => !(name in globalThis))).toEqual([])
  })

  it('runs on its own and marks the whole page as a floating scrollbar scope', () => {
    expect(document.documentElement.hasAttribute('data-nk-scrollbar')).toBe(false)
    run(extractNekoUiFloatbarScript(nekoUiScript))
    expect(document.documentElement.getAttribute('data-nk-scrollbar')).toBe('float')
  })

  it('carries the hover scroll of text cut off by an ellipsis', () => {
    const script = extractNekoUiFloatbarScript(nekoUiScript)
    expect(script).toContain('function installHoverScroll()')
    // the marks the console's own markup uses: it has no window.NekoUI to call
    expect(script).toContain("'data-nk-hover-row'")
    expect(script).toContain("'data-nk-hover-line'")
    expect(script).toContain("'data-nk-hover-tab'")
    expect(() => extractNekoUiFloatbarScript(nekoUiScript.replace(/\n\s*installHoverScroll\(\);\n/, '\n'))).toThrow(
      /missing required symbol: installHoverScroll\(\);/,
    )
  })

  it('keeps the scope a page template wrote on <html> before it ran', () => {
    document.documentElement.setAttribute('data-nk-scrollbar', 'native')
    run(extractNekoUiFloatbarScript(nekoUiScript))
    expect(document.documentElement.getAttribute('data-nk-scrollbar')).toBe('native')
  })

  it('throws fail-fast when a marker is missing or ambiguous', () => {
    expect(() => extractNekoUiFloatbarScript(nekoUiScript.replace(START, '// ── 滚动条 ──'))).toThrow(
      /Missing start anchor for section "floatbar-script"/,
    )
    expect(() => extractNekoUiFloatbarScript(nekoUiScript.replace(END, '// ── 离场 ──'))).toThrow(
      /Missing end anchor for section "floatbar-script"/,
    )
    expect(() => extractNekoUiFloatbarScript(`${nekoUiScript}\n${START}\n`)).toThrow(
      /Ambiguous start anchor for section "floatbar-script"/,
    )
  })

  it('throws fail-fast when the section no longer installs itself', () => {
    const broken = nekoUiScript.replace(/\n\s*installFloatbars\(\);\n/, '\n')
    expect(broken).not.toBe(nekoUiScript)
    expect(() => extractNekoUiFloatbarScript(broken)).toThrow(
      /missing required symbol: installFloatbars\(\);/,
    )
  })
})

// The console's scrollbars are the library's floating ones (virtual:neko-floatbar.js and the
// 「浮动滚动条」slice of the core styles): they float over the content and take no width.
// A page that styles its own native scrollbar again brings back the width it takes, or a gutter
// with nothing left to put in it. Same rule as docs/design/ui-overhaul/tools/design-lint.cjs
// for the main app: hiding a native scrollbar with `scrollbar-width: none` is fine.
const SRC = resolve(HERE, '../..')
const RULES: [RegExp, string][] = [
  [/::-webkit-scrollbar/, '::-webkit-scrollbar'],
  [/(?<![\w-])scrollbar-color\s*:/, 'scrollbar-color'],
  [/(?<![\w-])scrollbar-gutter\s*:/, 'scrollbar-gutter'],
  [/(?<![\w-])scrollbar-width\s*:(?!\s*none\s*(?:!important\s*)?[;}"'\r\n])/, 'scrollbar-width other than none'],
]

describe('console styles', () => {
  it('leave the scrollbars to the floating scrollbar', () => {
    // Hosted plugin surfaces are documents of their own inside an iframe: no floating scrollbar there.
    const files = (readdirSync(SRC, { recursive: true }) as string[])
      .filter((file) => /\.(vue|css)$/.test(file))
      .filter((file) => !file.replace(/\\/g, '/').startsWith('components/plugin/hosted/'))
    expect(files.length).toBeGreaterThan(50)
    const found: string[] = []
    for (const file of files) {
      readFileSync(join(SRC, file), 'utf8').split('\n').forEach((line, index) => {
        for (const [rule, what] of RULES) {
          if (rule.test(line)) found.push(`src/${file.replace(/\\/g, '/')}:${index + 1} ${what}`)
        }
      })
    }
    expect(found).toEqual([])
  })
})
