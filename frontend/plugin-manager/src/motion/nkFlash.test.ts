// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nkFlash, nkFlashOff } from './nkFlash'

describe('nkFlash / nkFlashOff', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.stubGlobal(
      'matchMedia',
      vi.fn(() => ({ matches: false })),
    )
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    document.body.replaceChildren()
  })

  it('adds is-just-lit and cleans it up when animations finish', async () => {
    const el = document.createElement('button')
    document.body.appendChild(el)
    let resolveAnim!: () => void
    const fakeAnim = {
      effect: {
        target: el,
        getComputedTiming: () => ({ endTime: 520 }),
      },
      finished: new Promise<void>((resolve) => {
        resolveAnim = resolve
      }),
    }
    el.getAnimations = vi.fn(() => [fakeAnim as unknown as Animation])

    nkFlash(el)
    expect(el.classList.contains('is-just-lit')).toBe(true)

    resolveAnim()
    await vi.advanceTimersByTimeAsync(0)
    expect(el.classList.contains('is-just-lit')).toBe(false)
  })

  it('falls back to timeout cleanup when animations never settle', () => {
    const el = document.createElement('button')
    document.body.appendChild(el)
    const fakeAnim = {
      effect: {
        target: el,
        getComputedTiming: () => ({ endTime: 520 }),
      },
      finished: new Promise<void>(() => {}),
    }
    el.getAnimations = vi.fn(() => [fakeAnim as unknown as Animation])

    nkFlashOff(el)
    expect(el.classList.contains('is-just-unlit')).toBe(true)

    vi.advanceTimersByTime(2500)
    expect(el.classList.contains('is-just-unlit')).toBe(false)
  })

  it('skips adding flash classes under prefers-reduced-motion: reduce', () => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn(() => ({ matches: true })),
    )
    const el = document.createElement('button')
    document.body.appendChild(el)

    nkFlash(el)
    nkFlashOff(el)
    expect(el.classList.contains('is-just-lit')).toBe(false)
    expect(el.classList.contains('is-just-unlit')).toBe(false)
  })
})
