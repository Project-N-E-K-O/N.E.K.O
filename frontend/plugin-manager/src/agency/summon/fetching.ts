/** What the host fetches by itself: how large it is, how far it is, why it did not come, and when it is there. */
import { computed, onBeforeUnmount, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { getRuntime, installDsh } from '@/api/console'
import type { RuntimeView } from '@/api/console'
import { describeConsoleError, formatBytes } from '@/components/power/powerFormat'
import { useWords } from '../words'
import { cancelInstall, readInstall, startInstall } from './client'
import type { InstallAnswer } from './client'

const EVERY_MS = 1500
/** What it takes on the disk once it is unpacked; the host does not say. */
const UNPACKED = '270 MB'
type T = (key: string, values?: Record<string, unknown>) => string

/** How far it is, or why it did not come; how large it is before it is fetched. */
export function wordsOfDsh(dsh: RuntimeView['dsh'], t: T, te: (key: string) => boolean): string {
  if (!dsh.supported) return t('power.runtime.dsh.unsupported')
  if (dsh.downloading) {
    return dsh.downloaded_bytes && dsh.download_bytes
      ? t('power.runtime.dsh.progress', { done: formatBytes(dsh.downloaded_bytes), total: formatBytes(dsh.download_bytes) })
      : t('power.runtime.dsh.starting')
  }
  if (dsh.last_error_code) return t(te(`power.errors.${dsh.last_error_code}`) ? `power.errors.${dsh.last_error_code}` : 'power.errors.dsh_install')
  return dsh.download_bytes ? t('power.runtime.dsh.size', { download: formatBytes(dsh.download_bytes), installed: UNPACKED }) : ''
}

const FAILED: Record<string, string> = { runtime_install_network: 'network', runtime_install_mismatch: 'mismatch', runtime_install_disk: 'disk', runtime_install_busy: 'busy' }
/** The same of another maker's. */
export function wordsOfInstall({ installing, install, install_problem: problem, install_error: error }: InstallAnswer, t: T): string {
  if (!install?.can) return t('kinds.fetch.unsupported')
  if (installing) {
    const doing = install.doing
    if (!doing?.done_bytes) return t('kinds.fetch.starting')
    // The last of it is the large one: what was fetched of it is being put in its place.
    if (doing.unpacking && doing.done_bytes >= doing.total_bytes) return t('kinds.fetch.unpacking')
    return t('kinds.fetch.progress', { done: formatBytes(doing.done_bytes), total: formatBytes(doing.total_bytes) })
  }
  if (problem || error) return t(`kinds.fetch.failed.${FAILED[problem?.code ?? ''] ?? 'other'}`, { short: formatBytes(problem?.short) })
  return install.download_bytes ? t('kinds.fetch.size', { download: formatBytes(install.download_bytes), installed: formatBytes(install.unpacked_bytes) }) : ''
}

/** How it stands, whichever it is. `part`: how much of it is here, in percent; null before anything is. `words`: in the language of now. */
interface Standing { can: boolean; coming: boolean; here: boolean; failed: boolean; part: number | null; words: () => string }
const partOf = (done?: number | null, total?: number | null) => (done && total ? Math.min(100, Math.round((done / total) * 100)) : null)

/** `changed`: it is there, or it is not coming any more: whoever shows it reads it anew. */
export function useFetching(name: string, changed: () => void) {
  const { t, te } = useI18n()
  const words = useWords()
  const now = ref<Standing | null>(null)
  const failure = ref<unknown>(null)
  const stopping = ref(false)
  let later: ReturnType<typeof setTimeout> | undefined
  let gone = false
  const ofDsh = ({ dsh }: RuntimeView): Standing => ({
    can: dsh.supported, coming: dsh.downloading, here: dsh.installed, failed: !!dsh.last_error_code && !dsh.downloading,
    part: partOf(dsh.downloaded_bytes, dsh.download_bytes), words: () => wordsOfDsh(dsh, t, te),
  })
  const ofOther = (answer: InstallAnswer): Standing => ({
    can: !!answer.install?.can, coming: answer.installing, here: !!answer.install?.installed && !answer.install.update, failed: !!answer.install_error,
    part: partOf(answer.install?.doing?.done_bytes, answer.install?.doing?.total_bytes), words: () => wordsOfInstall(answer, words.t),
  })
  const read = () => (name === 'dsh' ? getRuntime().then(ofDsh) : readInstall(name).then(ofOther))
  async function begin(): Promise<Standing> {
    if (name === 'dsh') return installDsh().then(ofDsh)
    const mine = asked
    await startInstall(name)
    // It has begun, whatever becomes of the next question; what the user did since has the say.
    if (mine === asked) now.value = { ...now.value!, coming: true, failed: false, part: null, words: () => words.t('kinds.fetch.starting') }
    return readInstall(name).then(ofOther)
  }
  /** An answer asked for before the user did something is older than that, and says nothing. */
  let asked = 0
  async function ask(what: () => Promise<Standing>) {
    clearTimeout(later)
    const mine = ++asked
    try {
      const told = await what()
      if (gone || mine !== asked) return
      const came = now.value?.coming
      now.value = told
      failure.value = null
      if (!told.coming && (told.here || came)) return changed()
    } catch (error) {
      if (gone || mine !== asked) return
      failure.value = error
    }
    // Also after an answer that did not come: it goes on over there.
    if (now.value?.coming) later = setTimeout(() => void ask(read), EVERY_MS)
  }
  void ask(read)
  onBeforeUnmount(() => { gone = true; clearTimeout(later) })
  async function stop() {
    stopping.value = true
    try {
      await ask(() => cancelInstall(name).then(read))
    } finally {
      stopping.value = false
    }
  }

  /** Nothing is known of it: that is to be asked for anew before anything can be fetched. */
  const lost = computed(() => !!failure.value && !now.value)
  /** It is here, and whoever asked for it did not see that yet. */
  const here = computed(() => !!now.value?.here && !now.value.coming)
  const coming = computed(() => !!now.value?.coming)
  const about = computed(() => (failure.value && !coming.value ? describeConsoleError(failure.value, t, te) : now.value && !here.value ? now.value.words() : ''))
  return {
    about, lost, here, coming, stopping, stop, failed: computed(() => !!now.value?.failed && !coming.value), part: computed(() => (coming.value ? now.value!.part : null)),
    can: computed(() => !!now.value?.can && !coming.value && !here.value), start: () => (here.value ? changed() : ask(lost.value ? read : begin)),
  }
}
