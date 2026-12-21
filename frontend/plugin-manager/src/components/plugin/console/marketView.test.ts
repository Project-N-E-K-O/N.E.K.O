import { describe, expect, it, vi } from 'vitest'

vi.mock('@/api/market', () => ({ getMarketUrl: vi.fn(async () => '') }))

import { claimMarketView, marketView, releaseMarketView } from './marketView'

/**
 * Switching tabs quickly can mount the next market page before the last one has faded out: the
 * search starts empty on every visit, while whether the market is set up stays known until the last
 * page goes (the head would hide its search and channel meanwhile).
 */
describe('what the market page and the head share', () => {
  it('starts each visit with an empty search, also when the last page is still fading out', () => {
    claimMarketView()
    marketView.available = true
    marketView.query = 'mail'
    claimMarketView()
    expect(marketView.query).toBe('')
    expect(marketView.available).toBe(true)
    releaseMarketView()
    expect(marketView.available).toBe(true)
    releaseMarketView()
    expect(marketView.available).toBeNull()
  })
})
