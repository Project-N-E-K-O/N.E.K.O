// @vitest-environment happy-dom
import { describe, expect, it, vi } from 'vitest'
import { createApp, h, ref } from 'vue'
import { overlaps, placeAsk, useAskPlacement } from './useAskPlacement'

describe('measured label stability', () => {
  it('retains fractional label positions while rejecting real size changes', () => {
    const anchor = { x: 220.05, y: 220 }
    vi.stubGlobal('requestAnimationFrame', () => 1)
    vi.stubGlobal('cancelAnimationFrame', () => {})
    const host = document.createElement('section')
    const cat = document.createElement('button')
    cat.dataset.cat = 'one'
    const label = document.createElement('button')
    label.dataset.askLabel = 'one'
    host.append(cat, label)
    document.body.append(host)
    let width = 72
    let height = 20
    Object.defineProperties(host, { clientWidth: { value: 500 }, clientHeight: { value: 400 } })
    Object.defineProperty(cat, 'offsetWidth', { value: 92 })
    Object.defineProperties(label, {
      offsetWidth: { get: () => width },
      offsetHeight: { get: () => height },
    })
    host.getBoundingClientRect = () => new DOMRect(0.1, 0.1, 500, 400)
    cat.getBoundingClientRect = () => new DOMRect(anchor.x + 0.1 - 46, anchor.y + 0.1 - 35, 92, 70)
    let placed!: ReturnType<typeof useAskPlacement>
    const app = createApp({
      setup() {
        placed = useAskPlacement({
          land: ref(host),
          members: ref([{ id: 'one', leader: false }]),
          asking: ref([{ id: 'one', leader: false }]),
          opened: ref(''),
          origin: () => ({ x: 0.5, y: 0.5 }),
          size: () => ({ width: 500, height: 400 }),
          noRoom: () => {},
        })
        return () => h('div')
      },
    })
    const mount = document.createElement('div')
    try {
      app.mount(mount)
      const before = { ...placed.placement.value.labels.one! }
      expect(before.right - before.left !== width || before.bottom - before.top !== height).toBe(
        true
      )
      anchor.x += 0.1
      anchor.y += 0.1
      placed.measure()
      expect(placed.placement.value.labels.one).toEqual(before)
      width += 1
      placed.measure()
      expect(
        placed.placement.value.labels.one!.right - placed.placement.value.labels.one!.left
      ).toBeCloseTo(width)
      height += 1
      placed.measure()
      expect(
        placed.placement.value.labels.one!.bottom - placed.placement.value.labels.one!.top
      ).toBeCloseTo(height)
    } finally {
      app.unmount()
      host.remove()
      vi.unstubAllGlobals()
    }
  })
})

describe('question placement', () => {
  it('allows explicit card overflow at the default single-familiar position without relaxing label bounds', () => {
    const anchor = { x: 160, y: 130, leader: false }
    const card = { width: 216, height: 110 }
    const bounds = { width: 320, height: 250 }
    expect(placeAsk(anchor, card, bounds, [])).toBeNull()
    const expanded = placeAsk(anchor, card, bounds, [], 128)!
    expect(expanded).not.toBeNull()
    expect(expanded.bottom).toBeGreaterThan(bounds.height)
  })
  it('keeps edge cards inside the territory and their pointer over the familiar', () => {
    for (const width of [200, 390, 760]) {
      for (const x of [30, width - 30]) {
        const spot = placeAsk(
          { x, y: 230, leader: false },
          { width: Math.min(216, width - 4), height: 70 },
          { width, height: 360 },
          []
        )!
        expect(spot).not.toBeNull()
        expect(spot.left).toBeGreaterThanOrEqual(2)
        expect(spot.right).toBeLessThanOrEqual(width - 2)
        expect(x - spot.left).toBeGreaterThanOrEqual(10)
        expect(spot.right - x).toBeGreaterThanOrEqual(10)
      }
    }
  })

  it('tries the other side when the preferred card would cover a cat or label', () => {
    const blocker = { left: 0, right: 400, top: 32, bottom: 130 }
    const spot = placeAsk(
      { x: 200, y: 200, leader: true },
      { width: 216, height: 70 },
      { width: 400, height: 350 },
      [blocker]
    )!
    expect(spot.below).toBe(true)
    expect(overlaps(spot, blocker)).toBe(false)
  })

  it('returns no inline slot when both sides are crowded or the content is too tall', () => {
    expect(
      placeAsk(
        { x: 200, y: 200, leader: false },
        { width: 216, height: 70 },
        { width: 400, height: 350 },
        [{ left: 0, right: 400, top: 32, bottom: 350 }]
      )
    ).toBeNull()
    expect(
      placeAsk(
        { x: 200, y: 200, leader: false },
        { width: 216, height: 500 },
        { width: 400, height: 350 },
        []
      )
    ).toBeNull()
  })
})
