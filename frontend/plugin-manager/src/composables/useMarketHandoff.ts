import { shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { deferredPanel } from '@/components/common/deferredPanel'
import { parseMarketHandoffQuery, type MarketHandoffRequest } from '@/utils/marketHandoff'

export const MarketHandoffDialog = deferredPanel(() => import('@/components/plugin/MarketHandoffDialog.vue'))
export const installedHandoff = shallowRef<{ pluginId: string | null } | null>(null)

/** Consume the request once, including when Electron reuses an existing view. */
export function useMarketHandoff() {
  const route = useRoute()
  const router = useRouter()
  const request = shallowRef<MarketHandoffRequest | null>(null)
  watch(() => [route.path, route.query] as const, ([page, query]) => {
    if (page !== '/plugins' && page !== '/market') return
    const parsed = parseMarketHandoffQuery(query)
    if (!parsed.hasHandoffParams) return
    const nextQuery = { ...query }
    delete nextQuery.openMarket
    delete nextQuery.marketPluginId
    delete nextQuery.marketVersion
    if (parsed.pluginId) {
      request.value = {
        pluginId: parsed.pluginId,
        version: parsed.version,
        nonce: (request.value?.nonce ?? 0) + 1,
      }
    }
    // The new console has a dedicated Market page instead of the old drawer.
    const path = parsed.openMarket && !parsed.pluginId ? '/market' : page
    void router.replace({ path, query: nextQuery, hash: route.hash })
  }, { immediate: true })
  return request
}
