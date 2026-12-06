import { describe, expect, it } from 'vitest'
import { overlaps, placeAsk } from './useAskPlacement'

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
