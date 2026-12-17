/**
 * What the Market tab and its buttons in the head share: the search, whether the market is set up
 * (the page finds out; the head follows, so the two never disagree), and the market's web address
 * for "open in browser" (read on its own: failing to read it hides only that link).
 */
import { reactive } from 'vue'
import { getMarketUrl } from '@/api/market'

export const marketView = reactive({
  query: '',
  /** Set by the page once it has asked: true when the market is set up and reachable. */
  available: null as boolean | null,
  /** The market's web address; empty while unknown. */
  webUrl: '',
})

let webUrlRequest: Promise<void> | null = null

/** Reads the market's address once (the API caches it too). */
export function loadMarketWebUrl(): Promise<void> {
  webUrlRequest ??= getMarketUrl()
    .then((url) => { marketView.webUrl = url || '' })
    .catch(() => { marketView.webUrl = '' })
    .finally(() => { webUrlRequest = null })
  return webUrlRequest
}

/**
 * Pages showing the market. Switching tabs quickly can mount the next market page before the last
 * one has faded out: whether the market is set up is forgotten only when the last one goes (the head
 * would hide its search and channel meanwhile), while each visit starts with an empty search.
 */
let pages = 0

export function claimMarketView() {
  pages += 1
  marketView.query = ''
}

export function releaseMarketView() {
  pages = Math.max(0, pages - 1)
  if (pages > 0) return
  marketView.query = ''
  marketView.available = null
}
