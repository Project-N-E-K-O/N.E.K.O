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
