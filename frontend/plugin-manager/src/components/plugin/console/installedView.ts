/**
 * What the Installed tab and its buttons in the head share: the search, the light filter,
 * which drawer is open, and the list's own loading. The head's buttons (InstalledHeadActions)
 * and the page (views/PluginList.vue) are two components; this module is the one place both read.
 */
import { reactive } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { AxiosError } from 'axios'
import { usePluginStore } from '@/stores/plugin'
import { isRequestTimeout } from '@/utils/request'

export type InstalledFilter = 'all' | 'running' | 'stopped' | 'error' | 'update'
export const INSTALLED_FILTERS: readonly InstalledFilter[] = ['all', 'running', 'stopped', 'error', 'update']

/** Drawers of the page: the mirrors (until settings take them) and packaging (until the developer center does). */
export type InstalledDrawer = 'mirror' | 'packages' | null

/** Statuses that mean the plugin stopped against its will. */
export const ERROR_STATUSES: ReadonlySet<string> = new Set(['crashed', 'load_failed', 'source_missing'])

export const installedView = reactive({
  query: '',
  filter: 'all' as InstalledFilter,
  drawer: null as InstalledDrawer,
  importOpen: false,
  importing: false,
  reloadingAll: false,
  /** Refreshes in flight: a first open shows that it is loading instead of an empty state. */
  pending: 0,
  /** The last refresh failed / finished with a warning (shown above the cards while they stay). */
  failed: false,
  warning: '',
})

/**
 * Leaving the tab: the next visit starts unfiltered, with no old failure shown. The import dialog
 * goes with the page, and with it the only thing that would ever report its upload as done: the
 * busy mark goes too, or importing would stay refused until the window is reloaded.
 */
let pages = 0
/** Which refresh may still write its outcome (the latest one, while a page is there to show it). */
let refreshSequence = 0

/**
 * The Installed page came on screen (a quick switch can mount it before the last one faded out).
 * It starts unfiltered, with no drawer or import dialog open and no old failure, whether or not the
 * last one is still fading out; the import's busy mark is the page's own business (views/PluginList.vue).
 */
export function claimInstalledView() {
  pages += 1
  resetVisit()
}

/**
 * The Installed page left: the shared state is cleared when the last one goes, and a refresh still
 * under way no longer gets to say how it went (a late failure would show on the next visit while it
 * loads). Each refresh still counts itself out of `pending` when it ends.
 */
export function releaseInstalledView() {
  pages = Math.max(0, pages - 1)
  if (pages === 0) {
    refreshSequence += 1
    resetInstalledView()
  }
}

function resetVisit() {
  installedView.query = ''
  installedView.filter = 'all'
  installedView.drawer = null
  installedView.importOpen = false
  installedView.failed = false
  installedView.warning = ''
}

export function resetInstalledView() {
  resetVisit()
  installedView.importing = false
}

type Translate = (key: string, values?: Record<string, unknown>) => string
export type RefreshMode = 'full' | 'after-change' | 'initial-open'


/** Reads the list again. `full` also asks the server to look for new plugins on disk. */
export async function refreshInstalled(mode: RefreshMode, t: Translate): Promise<void> {
  const pluginStore = usePluginStore()
  const sequence = ++refreshSequence
  let warning = ''
  let failed = false
  installedView.pending += 1
  try {
    if (mode === 'full' || mode === 'after-change') {
      const sync = await pluginStore.syncRegistryAndFetchSummaries({ invalidateInstalled: mode === 'after-change' })
      warning = sync.warningMessage || ''
    } else {
      try {
        const sync = await pluginStore.ensurePluginListRegistrySynced()
        warning = sync?.warningMessage || ''
        if (!sync) await pluginStore.fetchPluginSummaries()
      } catch (syncError) {
        console.warn('Failed to sync plugin registry on first plugin list open:', syncError)
        await pluginStore.fetchPluginSummaries()
        warning = t('messages.refreshPartialFailure')
      }
    }
    const status = mode === 'initial-open'
      ? await pluginStore.ensurePluginStatus()
      : await pluginStore.fetchPluginStatus(undefined, true)
    if (status === 'failed') warning ||= t('messages.refreshPartialFailure')
  } catch (error) {
    console.warn('Failed to refresh plugin data:', error)
    failed = true
  } finally {
    installedView.pending -= 1
    if (sequence === refreshSequence) {
      installedView.failed = failed
      installedView.warning = warning
    }
  }
  if (sequence === refreshSequence && warning) ElMessage.warning(warning)
}

/** Restarts every running plugin, after asking. */
export async function reloadAllPlugins(t: Translate): Promise<void> {
  const pluginStore = usePluginStore()
  const running = pluginStore.pluginSummariesWithStatus.filter((plugin) => plugin.status === 'running')
  if (running.length === 0 || installedView.reloadingAll) return
  try {
    await ElMessageBox.confirm(t('plugins.reloadAllConfirm', { count: running.length }), t('common.confirm'), {
      confirmButtonText: t('common.confirm'), cancelButtonText: t('common.cancel'), type: 'warning',
    })
  } catch {
    return
  }
  installedView.reloadingAll = true
  try {
    // Clears the "reload to apply" marks of the restarted plugins as well.
    const result = await pluginStore.reloadAll({ refresh: false })
    result.failed.forEach((item) => console.error(`Failed to reload plugin ${item.plugin_id}:`, item.error))
    if (result.failed.length === 0) ElMessage.success(t('plugins.reloadAllSuccess', { count: result.reloaded.length }))
    else ElMessage.warning(t('plugins.reloadAllPartial', { success: result.reloaded.length, fail: result.failed.length }))
  } catch (error) {
    console.error('Failed to reload all plugins:', error)
    if (!isRequestTimeout(error as AxiosError)) ElMessage.error(t('messages.reloadFailed'))
  } finally {
    installedView.reloadingAll = false
  }
  await refreshInstalled('after-change', t)
}
