import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import {
  extractNekoUiBlackgold,
  extractNekoUiCore,
  extractNekoUiPaw,
  REQUIRED_BLACKGOLD_TOKENS,
  REQUIRED_CONTRACT_TOKENS,
  REQUIRED_PAW_TOKENS,
} from './nekoUiExtract.mjs'

const NEKO_UI_CSS_PATH = fileURLToPath(
  new URL('../../../../../static/css/neko-ui.css', import.meta.url),
)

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

  it('throws fail-fast if a required contract token is missing', () => {
    const broken = source.replace('--nk-primary-ink: #215f97', '--nk-primary-ink: #000000')
    expect(() => extractNekoUiCore(broken)).toThrow(/missing required contract symbol/)
  })

  it('stays forward-compatible with PR #4629 upstream additions and prunes standalone-only nudge/details rules', () => {
    const withPr4629Additions = source
      .replace(
        '/* ---------- 8. 浮层 ---------- */',
        '/* ---------- 8. 浮层 ---------- */\n.nk-select__menu[data-nk-placement="down"].nk-surface-enter { animation-name: nk-dropdown-in; }',
      )
      .replace(
        '/* 旧名字，别处还在引用',
        '.nk details::details-content {\n  block-size: 0;\n}\n@keyframes nk-nudge-wash {\n  0% { --nk-nudge-wash: 0; }\n}\n/* 旧名字，别处还在引用',
      )
    const extracted = extractNekoUiCore(withPr4629Additions)
    expect(extracted).not.toContain('.nk-select__menu[data-nk-placement="down"].nk-surface-enter')
    expect(extracted).not.toContain('details::details-content')
    expect(extracted).not.toContain('@keyframes nk-nudge-wash')
  })

  it('provides blackgold hover/active variables without duplicating them when upstream defines them', () => {
    const bgCurrent = extractNekoUiBlackgold(source)
    expect(bgCurrent).toContain('--nk-tonal-hover-bg:')
    expect(bgCurrent).toContain('--nk-danger-hover-bg:')

    const withUpstreamBlackgoldVars = source.replace(
      '--nk-primary-soft: rgb(240 192 98 / .16);',
      '--nk-primary-soft: rgb(240 192 98 / .16);\n  --nk-tonal-hover-bg: rgb(240 192 98 / .22);\n  --nk-danger-hover-bg: rgb(255 154 144 / .18);',
    )
    const bgUpstream = extractNekoUiBlackgold(withUpstreamBlackgoldVars)
    expect(bgUpstream.match(/--nk-tonal-hover-bg:/g)?.length).toBe(1)
  })
})
