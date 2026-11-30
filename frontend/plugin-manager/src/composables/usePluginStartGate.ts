import {
  getPendingPermissions,
  getPermissionPanel,
  type PendingPermissions,
  type PermissionPanel,
} from '@/api/pluginPermissions'
import { PermissionStartDialog } from '@/components/plugin/permissionStartDialog'
import { usePermissionStartDialog } from '@/stores/permissionStartDialog'
import { usePluginStore } from '@/stores/plugin'
import { usePluginDependencyInstall } from '@/stores/pluginDependencyInstall'
import { getPythonDependencies } from '@/api/plugins'
import { dialogSections, startRequest, undecidedCount, type DialogRequest } from '@/utils/permissionDialogs'
import { validPanel, validPending } from '@/utils/permissionTab'
import { getLocale } from '@/i18n'

/** How long a manual start waits for the permission reads before it starts anyway. */
export const START_REVIEW_TIMEOUT_MS = 3000

/** Plugins whose manual start is in progress: a second click starts nothing. */
const starting = new Set<string>()

export interface StartReview {
  panel: PermissionPanel
  pending: PendingPermissions
  request: DialogRequest
  /** The UI language the panel was read in: the dialog reads it again if that changed. */
  panelLocale: string
}

function withTimeout<T>(work: Promise<T>, ms: number): Promise<T | null> {
  let timer: ReturnType<typeof setTimeout> | undefined
  const timeout = new Promise<null>((resolve) => {
    timer = setTimeout(() => resolve(null), ms)
  })
  return Promise.race([work, timeout]).finally(() => clearTimeout(timer))
}

/**
 * What to show before starting: dialog ① while the plugin was never decided,
 * ③ when an update asks for more, or, for a plugin with no usable
 * declaration, the high-risk items the scan found. Null (start at once) when
 * nothing waits, when a read fails or is too slow, or when the panel has
 * nothing left undecided among what the dialog would list.
 */
export async function readStartReview(
  pluginId: string,
  timeoutMs = START_REVIEW_TIMEOUT_MS,
): Promise<StartReview | null> {
  // Loaded alongside the first read; only waited for when a dialog is shown.
  const dialogModule = PermissionStartDialog.preload()
  dialogModule.catch(() => undefined)
  const read = async (): Promise<StartReview | null> => {
    const pending = await getPendingPermissions()
    if (!validPending(pending)) return null
    const request = startRequest(pending, pluginId)
    if (!request) return null
    // The panel request is sent in this language (read when the request is made).
    const panelLocale = getLocale()
    const [panel] = await Promise.all([getPermissionPanel(pluginId), dialogModule])
    if (!validPanel(panel)) return null
    // The pending list reads the last scan as stored; the panel checks it
    // against the plugin's files and may have queued a new scan, and an item
    // may have been decided between the two reads. The panel is newer: with
    // nothing left to decide there, no dialog is shown.
    if (undecidedCount(dialogSections(panel, request)) === 0) return null
    return { panel, pending, request, panelLocale }
  }
  try {
    return await withTimeout(read(), timeoutMs)
  } catch {
    return null
  }
}

/**
 * A manual start from the plugin's own start button. The dialog never blocks
 * the start: "Start" is always there. Other starts call the store directly.
 */
export function usePluginStartGate() {
  const pluginStore = usePluginStore()
  const dialog = usePermissionStartDialog()

  /**
   * A plugin that ships uv.lock instead of vendor/ installs its Python
   * dependencies first, after the user confirms the list. False when the
   * dialog was closed before they were installed. A failed or slow status read
   * never blocks: the start itself then reports what is wrong.
   */
  async function ensureDependencies(pluginId: string) {
    let pending = false
    try {
      // Silent: this probe runs before every manual start; the start reports real problems.
      // Bounded like the permission reads: a slow server never holds the
      // start; the server's own start gate still refuses a pending plugin.
      const status = await withTimeout(
        getPythonDependencies(pluginId, { suppressErrorMessage: true }),
        START_REVIEW_TIMEOUT_MS,
      )
      pending = status?.pending === true
    } catch {
      return true
    }
    if (!pending) return true
    const plugin = pluginStore.getPluginById(pluginId)
    // Resolved lazily: callers that never start a pending plugin need no store for it.
    return usePluginDependencyInstall().request(pluginId, plugin?.name || pluginId)
  }

  /** True when the plugin was started; false when the user chose not to, or a start was already on its way. */
  async function startWithReview(pluginId: string): Promise<boolean> {
    if (starting.has(pluginId)) return false
    starting.add(pluginId)
    try {
      const review = await readStartReview(pluginId)
      if (review) {
        const pluginName = pluginStore.getPluginById(pluginId)?.name || pluginId
        if (!(await dialog.ask({ ...review, pluginName }))) return false
      }
      if (!(await ensureDependencies(pluginId))) return false
      await pluginStore.start(pluginId)
      return true
    } finally {
      starting.delete(pluginId)
    }
  }

  return { startWithReview }
}
