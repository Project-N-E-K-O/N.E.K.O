/** DeepSeek Harness, which the host fetches by itself: how large it is, how far it is, and when it is there. */
import { computed, onBeforeUnmount, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { getRuntime, installDsh } from '@/api/console'
import type { RuntimeView } from '@/api/console'
import { describeConsoleError, formatBytes } from '@/components/power/powerFormat'

const EVERY_MS = 1500
/** What it takes on the disk once it is unpacked; the host does not say. */
const UNPACKED = '270 MB'

/** How far it is, or why it did not come; how large it is before it is fetched. */
export function wordsOfDsh(dsh: RuntimeView['dsh'], t: (key: string, values?: Record<string, unknown>) => string, te: (key: string) => boolean): string {
  if (!dsh.supported) return t('power.runtime.dsh.unsupported')
  if (dsh.downloading) {
    return dsh.downloaded_bytes && dsh.download_bytes
      ? t('power.runtime.dsh.progress', { done: formatBytes(dsh.downloaded_bytes), total: formatBytes(dsh.download_bytes) })
      : t('power.runtime.dsh.starting')
  }
  if (dsh.last_error_code) return t(te(`power.errors.${dsh.last_error_code}`) ? `power.errors.${dsh.last_error_code}` : 'power.errors.dsh_install')
  return dsh.download_bytes ? t('power.runtime.dsh.size', { download: formatBytes(dsh.download_bytes), installed: UNPACKED }) : ''
}

export function useFetching(there: () => void) {
  const { t, te } = useI18n()
  const now = ref<RuntimeView['dsh'] | null>(null)
  const failure = ref<unknown>(null)
  let later: ReturnType<typeof setTimeout> | undefined
  let gone = false
  async function ask(what: () => Promise<RuntimeView>) {
    clearTimeout(later)
    try {
      const read = (await what()).dsh
      if (gone) return
      now.value = read
      failure.value = null
      if (read.installed) return there()
    } catch (error) {
      if (gone) return
      failure.value = error
    }
    // Also after an answer that did not come: it goes on over there.
    if (now.value?.downloading) later = setTimeout(() => void ask(getRuntime), EVERY_MS)
  }
  void ask(getRuntime)
  onBeforeUnmount(() => { gone = true; clearTimeout(later) })

  /** Nothing is known of it: that is to be asked for anew before anything can be fetched. */
  const lost = computed(() => !!failure.value && !now.value)
  /** It is here, and whoever asked for it did not see that yet. */
  const here = computed(() => !!now.value?.installed)
  const failed = computed(() => !!now.value?.last_error_code && !now.value.downloading)
  const about = computed(() => {
    const dsh = now.value
    if (failure.value && !dsh?.downloading) return describeConsoleError(failure.value, t, te)
    return dsh && !dsh.installed ? wordsOfDsh(dsh, t, te) : ''
  })
  return { about, lost, here, failed, can: computed(() => !!now.value?.supported && !now.value.downloading && !now.value.installed), start: () => (here.value ? there() : ask(lost.value ? getRuntime : installDsh)) }
}
