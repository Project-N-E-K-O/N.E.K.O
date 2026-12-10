/**
 * What the Market tab and its buttons in the head share: the search, and the market's web address
 * (no address: the market is not set up, and the head leaves out the account and the browser link).
 */
import { reactive } from 'vue'
import { getMarketUrl } from '@/api/market'

export const marketView = reactive({
  query: '',
  /** The market's web address; empty while unknown or when the market is not set up. */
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

export function resetMarketView() {
  marketView.query = ''
}
