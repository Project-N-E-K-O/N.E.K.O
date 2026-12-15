import { shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import { deferredPanel } from '@/components/common/deferredPanel'
import { parseMarketHandoffQuery, type MarketHandoffRequest } from '@/utils/marketHandoff'

export const MarketHandoffDialog = deferredPanel(() => import('@/components/plugin/MarketHandoffDialog.vue'))
export const installedHandoff = shallowRef<{ pluginId: string | null } | null>(null)

/** Keep the head until its dialog has finished, including while the module loads. */
export function useMarketHandoff() {
  const route = useRoute()
  const router = useRouter()
  const { t } = useI18n()
  const handoff = shallowRef<MarketHandoffRequest | null>(null)
  const waiting: MarketHandoffRequest[] = []
  let nonce = 0

  function enqueue(pluginId: string, version: string) {
    const matches = (item: MarketHandoffRequest) => item.pluginId === pluginId && item.version === version
    if (handoff.value && matches(handoff.value)) {
      // Reveal a minimized task on a repeat click without starting another lookup.
      handoff.value = { ...handoff.value }
      return
    }
    if (waiting.some(matches)) return
    const request = { pluginId, version, nonce: ++nonce }
    if (!handoff.value) handoff.value = request
    else {
      waiting.push(request)
      ElMessage.info(t('market.handoff.queued'))
    }
  }

  function finishHandoff(completed: number) {
    if (handoff.value?.nonce !== completed) return
    handoff.value = waiting.shift() ?? null
  }

  // A second push cancels an in-flight navigation. Wait for the previous leave
  // guard and query cleanup so rapid repeats also receive the right acknowledgement.
  let navigation: Promise<boolean> | undefined
  let clearingQuery: Promise<unknown> | undefined
  function navigateToHandoff(query: Record<string, string>): Promise<boolean> {
    const navigate = async () => {
      if (clearingQuery) await clearingQuery
      const failure = await router.push({ path: '/plugins', query })
      return !failure
    }
    const result = (navigation ? navigation.then(navigate) : navigate()).catch(() => false)
    navigation = result
    void result.then(() => {
      if (navigation === result) navigation = undefined
    })
    return result
  }

  watch(() => [route.path, route.query] as const, ([page, query]) => {
    if (page !== '/plugins' && page !== '/market') return
    const parsed = parseMarketHandoffQuery(query)
    if (!parsed.hasHandoffParams) return
    const nextQuery = { ...query }
    delete nextQuery.openMarket
    delete nextQuery.marketPluginId
    delete nextQuery.marketVersion
    if (parsed.pluginId) enqueue(parsed.pluginId, parsed.version)
    // The new console has a dedicated Market page instead of the old drawer.
    const path = parsed.openMarket && !parsed.pluginId ? '/market' : page
    // Cleanup is best effort. A rejected replace must not block future links.
    clearingQuery = Promise.resolve(router.replace({ path, query: nextQuery, hash: route.hash })).catch(() => undefined)
  }, { immediate: true })
  return { handoff, finishHandoff, navigateToHandoff }
}
