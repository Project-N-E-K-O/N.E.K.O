// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { initNkInteractionFlash, nkFlash, nkFlashOff } from './nkFlash'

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

  it('ends the moment as soon as the element stops being lit', async () => {
    const seg = document.createElement('div')
    seg.className = 'nk-seg'
    seg.innerHTML = '<button aria-pressed="true">A</button><button aria-pressed="false">B</button>'
    document.body.appendChild(seg)
    const [first, second] = Array.from(seg.querySelectorAll('button'))

    nkFlash(first)
    expect(first.classList.contains('is-just-lit')).toBe(true)

    // Picking the other one: the first one is no longer lit, so its moment is over at once.
    first.setAttribute('aria-pressed', 'false')
    second.setAttribute('aria-pressed', 'true')
    await Promise.resolve()
    expect(first.classList.contains('is-just-lit')).toBe(false)
  })

  it('keeps the moment while the element stays lit, including a state painted a tick later', async () => {
    const link = document.createElement('a')
    document.body.appendChild(link)

    // Vue may paint aria-current after the flash call: not lit yet is not the end of the moment.
    nkFlash(link)
    await Promise.resolve()
    link.setAttribute('aria-current', 'page')
    link.classList.add('nav-item--active')
    await Promise.resolve()
    expect(link.classList.contains('is-just-lit')).toBe(true)

    link.removeAttribute('aria-current')
    await Promise.resolve()
    expect(link.classList.contains('is-just-lit')).toBe(false)
  })

  it('ends the moment of a radio pushed out by another one in its group', () => {
    document.body.innerHTML =
      '<input type="radio" name="choice" id="granted"><input type="radio" name="choice" id="denied">'
    const granted = document.getElementById('granted') as HTMLInputElement
    const denied = document.getElementById('denied') as HTMLInputElement
    granted.checked = true
    nkFlash(granted)
    expect(granted.classList.contains('is-just-lit')).toBe(true)

    // The radio that loses the choice gets no change event of its own.
    denied.checked = true
    denied.dispatchEvent(new Event('change', { bubbles: true }))
    expect(granted.checked).toBe(false)
    expect(granted.classList.contains('is-just-lit')).toBe(false)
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

describe('initNkInteractionFlash', () => {
  let frames: FrameRequestCallback[] = []
  const flushFrames = () => {
    while (frames.length) frames.splice(0).forEach((callback) => callback(0))
  }

  beforeEach(() => {
    frames = []
    vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: false })))
    vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => frames.push(callback))
    initNkInteractionFlash()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    document.body.replaceChildren()
  })

  it('ends the inner moment of a segmented option once its wrapper is no longer active', async () => {
    // Element Plus keeps the state on the wrapper (.is-active) and the lit part is the inner span.
    document.body.innerHTML =
      '<div class="wb-segmented">' +
      '<label class="el-radio-button" id="a"><span class="el-radio-button__inner">A</span></label>' +
      '<label class="el-radio-button is-active" id="b"><span class="el-radio-button__inner">B</span></label>' +
      '</div>'
    const a = document.getElementById('a') as HTMLElement
    const b = document.getElementById('b') as HTMLElement
    const inner = a.querySelector('.el-radio-button__inner') as HTMLElement

    inner.click()
    a.classList.add('is-active')
    b.classList.remove('is-active')
    flushFrames()
    expect(inner.classList.contains('is-just-lit')).toBe(true)

    // The other option is picked while A is still lighting up.
    a.classList.remove('is-active')
    b.classList.add('is-active')
    await Promise.resolve()
    expect(inner.classList.contains('is-just-lit')).toBe(false)
  })

  it('lets an untick mid-moment play its own moment (the paw lifts)', async () => {
    document.body.innerHTML = '<label class="el-checkbox" id="box"><span class="el-checkbox__inner"></span></label>'
    const box = document.getElementById('box') as HTMLElement
    const inner = box.querySelector('.el-checkbox__inner') as HTMLElement

    inner.click()
    box.classList.add('is-checked')
    flushFrames()
    expect(inner.classList.contains('is-just-lit')).toBe(true)

    inner.click()
    box.classList.remove('is-checked')
    await Promise.resolve()
    flushFrames()
    expect(inner.classList.contains('is-just-lit')).toBe(false)
    expect(inner.classList.contains('is-just-unlit')).toBe(true)
  })
})
