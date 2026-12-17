// @vitest-environment happy-dom
import { afterEach, describe, expect, it } from 'vitest'
import { SIDE_SWAP, sideSwapMotion } from './policy'

/**
 * One tab's page giving way to another: the old one fades where it is, quickly; only the new one
 * moves, a few pixels from its tab's side, and starts already partly visible (pr-pitfalls.md).
 */

function theme(base: string) {
  document.documentElement.style.setProperty('--nk-t-base', base)
  document.documentElement.style.setProperty('--console-ease-exit', 'cubic-bezier(.4, 0, 1, 1)')
  document.documentElement.style.setProperty('--console-ease-enter', 'cubic-bezier(0, 0, .2, 1)')
}
afterEach(() => { document.documentElement.removeAttribute('style') })

describe('the side swap of a tab’s page', () => {
  it('fades the old page in place within the first third, faster and faster', () => {
    theme('360ms')
    const { frames, timing } = sideSwapMotion(true, 1)
    expect(frames).toEqual([{ opacity: 1 }, { opacity: 0 }])
    expect(frames.some((frame) => 'transform' in frame)).toBe(false)
    expect(timing).toEqual({ duration: Math.round(360 * SIDE_SWAP.out), easing: 'cubic-bezier(.4, 0, 1, 1)' })
  })

  it('brings the new page in from its tab’s side, already partly there, fast at first', () => {
    theme('360ms')
    expect(sideSwapMotion(false, 1)).toEqual({
      frames: [{ opacity: 0.35, transform: 'translate3d(12px, 0, 0)' }, { opacity: 1, transform: 'translate3d(0, 0, 0)' }],
      timing: { duration: 360, easing: 'cubic-bezier(0, 0, .2, 1)' },
    })
    expect(sideSwapMotion(false, -1).frames[0]).toMatchObject({ transform: 'translate3d(-12px, 0, 0)' })
  })

  it('derives the shift from the theme’s base time, within 4 to 12 pixels', () => {
    theme('150ms')
    expect(sideSwapMotion(false, 1).frames[0]).toMatchObject({ transform: 'translate3d(5px, 0, 0)' })
    theme('60ms')
    expect(sideSwapMotion(false, 1).frames[0]).toMatchObject({ transform: 'translate3d(4px, 0, 0)' })
    theme('0.9s')
    expect(sideSwapMotion(false, -1).frames[0]).toMatchObject({ transform: 'translate3d(-12px, 0, 0)' })
  })

  it('omits transform when entering with zero direction (no lateral travel)', () => {
    theme('360ms')
    const zero = sideSwapMotion(false, 0)
    expect(zero).toEqual({
      frames: [{ opacity: 0.35 }, { opacity: 1 }],
      timing: { duration: 360, easing: 'cubic-bezier(0, 0, .2, 1)' },
    })
    expect(zero.frames.some((frame) => 'transform' in frame)).toBe(false)
    expect(sideSwapMotion(false, Number.NaN).frames.some((frame) => 'transform' in frame)).toBe(false)
  })
})
