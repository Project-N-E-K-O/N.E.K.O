/**
 * Once the plugin service answers again after the console had marked it as
 * gone, read the plugins anew: what they are and whether they run may have
 * changed while it was away, and nobody would know to press "Refresh".
 *
 * Quiet: the banner that said the service was gone goes away, and what is
 * shown catches up. A read that fails leaves what was shown.
 */
import { watch } from 'vue'
import { useConnectionStore } from '@/stores/connection'
import { usePluginStore } from '@/stores/plugin'

export function useReconnectRefresh() {
  const connection = useConnectionStore()
  const plugins = usePluginStore()
  let reading: Promise<unknown> | null = null

  async function readAgain() {
    const results = await Promise.allSettled([plugins.refreshLoadedPluginData(), plugins.fetchPluginStatus()])
    for (const result of results) {
      if (result.status === 'rejected') console.warn('[reconnect] plugins could not be read again', result.reason)
    }
  }

  watch(() => connection.disconnected, (gone, wasGone) => {
    if (gone || !wasGone || reading) return
    reading = readAgain().finally(() => { reading = null })
  })
}
