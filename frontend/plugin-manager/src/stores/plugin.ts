/**
 * 插件状态管理
 */
import { defineStore } from 'pinia'
import { ref, computed, reactive } from 'vue'
import type { AxiosError } from 'axios'
import { readErrorCode } from '@/utils/request'
import { announcePluginRuntimeChange } from '@/composables/usePluginRuntimeChanges'
import {
  getPlugins,
  getPlugin,
  getPluginSummaries,
  getPluginStatus,
  startPlugin,
  stopPlugin,
  reloadPlugin,
  reloadAllPlugins,
  refreshPluginsRegistry,
  setPluginAutoStart,
} from '@/api/plugins'
import { getPluginConfigApplicationState } from '@/api/config'
import type { PluginListSummary } from '@/api/plugins'
import { getLocale, i18n } from '@/i18n'
import type { PluginMeta, PluginStatusData } from '@/types/api'
import { PluginStatus as StatusEnum } from '@/utils/constants'
import { reconcilePluginSnapshot } from '@/utils/reconcilePluginSnapshot'
import {
  pendingReloadPlugins,
  pendingReloadRevision,
  pendingReloadRevisionSnapshot,
  setPendingReload,
  hasPendingReload,
} from '@/utils/pendingReload'

type RegistrySyncResult = {
  registryRefreshed: boolean
  warningMessage: string | null
}

type RegistrySyncOptions = {
  preserveMessagesOn404?: boolean
  /** Mutations invalidate even when the installed version is unchanged. */
  invalidateInstalled?: boolean
}

/** `superseded` is benign only after the replacing query has applied a snapshot. */
export type PluginStatusRefreshResult = 'applied' | 'failed' | 'superseded'

type PluginMutationOptions = {
  refresh?: boolean
}

/** Keep refresh rejection semantics while exposing successful subrequests. */
export class PluginDataRefreshError extends Error {
  readonly cause: unknown

  constructor(cause: unknown, readonly successfulRequests: number) {
    super(cause instanceof Error ? cause.message : String(cause))
    this.name = 'PluginDataRefreshError'
    this.cause = cause
  }
}

export const usePluginStore = defineStore('plugin', () => {
  // 状态
  const pluginSummaries = ref<PluginListSummary[]>([])
  const pluginDetails = ref<Record<string, PluginMeta>>({})
  const pluginStatuses = ref<Record<string, PluginStatusData>>({})
  const pluginStatusSnapshotLoaded = ref(false)
  const pluginStatusFetchedAt = ref(0)
  const PLUGIN_SNAPSHOT_MAX_AGE = 10_000
  const pluginSummarySnapshotLoaded = ref(false)
  const pluginSummaryFetchedAt = ref(0)
  const pluginSummaryFetchedLocale = ref<string | null>(null)
  // Consumers of installation provenance invalidate even if a follow-up
  // registry/list request fails after the installation itself succeeded.
  const registryRevision = ref(0)
  let statusReadSequence = 0
  let lifecycleMutationSeq = 0
  const activeStartOrReloadSeqs = new Map<string, Set<number>>()
  const latestConfirmedStartOrReloadSeq = new Map<string, number>()
  const deferredStopInvalidation = new Map<string, { stopSeq: number; metadataTicket: number }>()
  const runtimeStatusTickets = new Map<string, number>()
  // Request ticket of the latest running status per plugin. Metadata and
  // status requests share one sequence, so one rule covers every arrival
  // order: a dependencies_pending entry requested before a running status
  // was requested is over (the dependencies got installed and it started),
  // even if it arrives later or a metadata refresh failed; one requested
  // after it still shows.
  // Reactive: a late running that only records its ticket must still recompute the list.
  const lastRunningTicket = reactive(new Map<string, number>())
  function noteRuntimeStatus(pluginId: string, data: PluginStatusData | undefined, statusTicket: number) {
    if (runtimeStatus(data) === 'running') {
      lastRunningTicket.set(pluginId, Math.max(statusTicket, lastRunningTicket.get(pluginId) ?? 0))
    }
  }
  const metadataStatuses = ref<Record<string, { status: string; ticket: number }>>({})
  
  // 防止请求堆积：正在进行的请求
  let pendingFetchStatus: Promise<PluginStatusRefreshResult> | null = null
  let latestStatusRefresh = { ticket: 0, applied: false }
  type SummaryRefreshState =
    | { seq: number; status: 'pending'; promise: Promise<void> }
    | { seq: number; status: 'applied' }
    | { seq: number; status: 'failed'; error: unknown }

  let pendingFetchSummaries: Promise<void> | null = null
  let pendingFetchSummariesLocale: string | null = null
  let latestSummariesRefresh: SummaryRefreshState = { seq: 0, status: 'applied' }
  const pendingFetchDetails = new Map<string, Promise<void>>()
  let pendingPluginListRegistrySync: Promise<RegistrySyncResult> | null = null
  const pluginListRegistrySynced = ref(false)
  // 请求超时自动清理（防止请求堆积）
  const REQUEST_TIMEOUT = 15000 // 15秒
  // 请求序列号，用于忽略过期响应
  let fetchStatusSeq = 0
  let fetchSummariesSeq = 0
  const fetchDetailSeq = new Map<string, number>()
  // Auto-start values confirmed by a PUT, tagged with a save sequence. A summary
  // request that started before the save still publishes, but with the confirmed
  // value laid over its stale runtime_auto_start.
  let autoStartSaveSeq = 0
  const confirmedAutoStart = new Map<string, { value: boolean, seq: number }>()
  const applicationStateQuerySeq = new Map<string, number>()
  const applicationStateAppliedSeq = new Map<string, number>()

  // 不再把 `runtime_enabled=false` 提升成 DISABLED 状态：
  // 历史上 stop 写 `runtime_overrides.json[pid]=false`，下次启动 plugin
  // 不被 import，前端拿到 status=stopped 但又被 enabled=false 覆盖成
  // disabled，按钮被 isDisabled 拦截 → 用户"停过就再也开不起来"。
  // 现在直接信任 runtime status（stopped / running / load_failed），
  // start API 会把 `enabled` override 翻回 true；默认模式下 stop 不再
  // 写入 enabled=false，临时停止只改变当前进程。`auto_start` 默认不随
  // 手动启停改写，只由独立的自动启动开关（PUT /plugin/{id}/auto-start）设置。
  function reportedStatus(data: unknown): string | undefined {
    if (!data || typeof data !== 'object') return
    const value = (data as { status?: unknown }).status
    const status = typeof value === 'string' ? value
      : value && typeof value === 'object' ? (value as { status?: unknown }).status : undefined
    return typeof status === 'string' && status.length > 0 ? status : undefined
  }

  function runtimeStatus(data: PluginStatusData | undefined): string | undefined {
    // Plugin reports are arbitrary business data cached across process stops.
    // Only the server's synthetic snapshot is based on the host's liveness.
    if (data?.source !== 'main_process_synthetic') return
    const status = reportedStatus(data)
    return status === 'running' || status === 'stopped' || status === 'crashed' || status === 'standby'
      ? status
      : undefined
  }

  function recordMetadataStatus(plugin: PluginListSummary, ticket: number) {
    if (typeof plugin.status !== 'string' || !plugin.status) return
    if (ticket < (metadataStatuses.value[plugin.id]?.ticket ?? 0)) return
    metadataStatuses.value[plugin.id] = { status: plugin.status, ticket }
    const deferred = deferredStopInvalidation.get(plugin.id)
    if (deferred && ticket > deferred.metadataTicket) {
      deferredStopInvalidation.delete(plugin.id)
    }
  }

  function displayStatus(plugin: PluginListSummary): string {
    const metadata = metadataStatuses.value[plugin.id]
    const status = metadata?.status || plugin.status || StatusEnum.STOPPED
    // Registry faults cannot be learned from /plugin/status: for a plugin
    // without a host it can synthesize "stopped". Only new metadata clears them.
    if (status === 'load_failed' || status === 'source_missing') return status
    const runtime = runtimeStatus(pluginStatuses.value[plugin.id])
    const runtimeIsNewer = runtime && (runtimeStatusTickets.get(plugin.id) ?? 0) >= (metadata?.ticket ?? 0)
    // Pending dependencies hold over a synthesized stop until a newer runtime
    // status says it runs: installing them and starting it ends the state for
    // that metadata entry, even if the metadata refresh afterwards failed.
    if (status === 'dependencies_pending') {
      if ((lastRunningTicket.get(plugin.id) ?? -1) >= (metadata?.ticket ?? 0)) {
        return runtimeIsNewer ? runtime : StatusEnum.STOPPED
      }
      return status
    }
    // Standby plugins intentionally have no live host process, so older or
    // synthetic /plugin/status snapshots may report "stopped". Keep metadata
    // "standby" until runtime reports running/crashed or fresh metadata clears it.
    if (status === 'standby') {
      if ((lastRunningTicket.get(plugin.id) ?? -1) >= (metadata?.ticket ?? 0)) {
        return runtimeIsNewer ? runtime : StatusEnum.STOPPED
      }
      if (runtime === 'stopped') {
        return status
      }
    }
    return runtimeIsNewer ? runtime : status
  }


  function withDisplayState<P extends PluginListSummary>(plugin: P) {
    return {
      ...plugin,
      status: displayStatus(plugin),
      enabled: plugin.runtime_enabled !== false,
      autoStart: plugin.runtime_auto_start === true,
    }
  }

  function withConfirmedAutoStart<P extends PluginListSummary>(plugin: P, value: boolean): P {
    return {
      ...plugin,
      runtime_auto_start: value,
      ...(value ? { runtime_enabled: true, autostart_pending: false } : {}),
    }
  }

  // Read precedence: detail > summary.
  function resolvePluginById(pluginId: string) {
    const plugin = pluginDetails.value[pluginId]
      || pluginSummaries.value.find(item => item.id === pluginId)
    return plugin ? withDisplayState(plugin) : null
  }

  const pluginSummariesWithStatus = computed(() => pluginSummaries.value.map(withDisplayState))

  function responseStatus(error: unknown): unknown {
    return (error as { response?: { status?: unknown } } | null)?.response?.status
  }

  async function settleSupersededSummary(seq: number): Promise<void> {
    const latest = latestSummariesRefresh
    if (latest.seq <= seq) return
    if (latest.status === 'pending') {
      await latest.promise
      return
    }
    if (latest.status === 'failed') {
      throw latest.error ?? new Error('Plugin summaries refresh failed')
    }
  }

  async function fetchPluginSummaries(force = false, options: RegistrySyncOptions = {}) {
    const requestLocale = getLocale()
    if (!force && pendingFetchSummaries && pendingFetchSummariesLocale === requestLocale) {
      return pendingFetchSummaries
    }
    const seq = ++fetchSummariesSeq
    const statusTicket = ++statusReadSequence
    const savesBefore = autoStartSaveSeq
    pendingFetchSummariesLocale = requestLocale
    let settled = false
    const request = (async () => {
      let superseded = false
      try {
        const response = await getPluginSummaries(requestLocale, options.preserveMessagesOn404
          ? { preserveMessagesOn404: true }
          : undefined)
        if (seq !== fetchSummariesSeq) {
          superseded = true
        } else {
          const nextSummaries = (response.plugins || []).map((plugin) => {
            const saved = confirmedAutoStart.get(plugin.id)
            return saved && saved.seq > savesBefore ? withConfirmedAutoStart(plugin, saved.value) : plugin
          })
          // Removal also fences reads issued while this summary was in flight.
          // Live plugins still use the original read ticket below.
          prunePluginCaches(new Set(nextSummaries.map(plugin => plugin.id)), ++statusReadSequence)
          nextSummaries.forEach(plugin => recordMetadataStatus(plugin, statusTicket))
          pluginSummaries.value = reconcilePluginSnapshot(pluginSummaries.value, nextSummaries)
          pluginSummarySnapshotLoaded.value = true
          pluginSummaryFetchedAt.value = Date.now()
          pluginSummaryFetchedLocale.value = requestLocale
          latestSummariesRefresh = { seq, status: 'applied' }
        }
      } catch (err) {
        if (seq === fetchSummariesSeq) {
          latestSummariesRefresh = { seq, status: 'failed', error: err }
          throw err
        }
        superseded = true
      } finally {
        settled = true
        if (seq === fetchSummariesSeq) {
          pendingFetchSummaries = null
          pendingFetchSummariesLocale = null
        }
      }
      if (superseded) {
        await settleSupersededSummary(seq)
      }
    })()
    if (!settled && seq === fetchSummariesSeq) {
      pendingFetchSummaries = request
      latestSummariesRefresh = { seq, status: 'pending', promise: request }
    }
    return request
  }

  async function ensurePluginSummaries(maxAgeMs = PLUGIN_SNAPSHOT_MAX_AGE) {
    const locale = getLocale()
    const fresh = pluginSummarySnapshotLoaded.value
      && pluginSummaryFetchedLocale.value === locale
      && Date.now() - pluginSummaryFetchedAt.value < maxAgeMs
    if (fresh) return
    await fetchPluginSummaries()
  }

  async function fetchPluginDetail(pluginId: string, force = false) {
    const existing = pendingFetchDetails.get(pluginId)
    if (existing && !force) return existing
    const requestLocale = getLocale()
    const savesBefore = autoStartSaveSeq
    const seq = (fetchDetailSeq.get(pluginId) || 0) + 1
    const statusTicket = ++statusReadSequence
    fetchDetailSeq.set(pluginId, seq)
    // A locale switch or a summary that dropped this plugin bumps the fence.
    // The late response must not republish the detail it fetched.
    const stillCurrent = () => fetchDetailSeq.get(pluginId) === seq && getLocale() === requestLocale
    const request: Promise<void> = (async () => {
      try {
        const detail = await getPlugin(pluginId, requestLocale)
        if (!stillCurrent()) return
        recordMetadataStatus(detail, statusTicket)
        const saved = confirmedAutoStart.get(pluginId)
        pluginDetails.value = { ...pluginDetails.value, [pluginId]: saved && saved.seq > savesBefore
          ? withConfirmedAutoStart(detail, saved.value) : detail }
      } catch (error) {
        const status = responseStatus(error)
        if (status !== 404 && status !== 405) throw error
        // Compatibility with older plugin servers: the old full list endpoint
        // remains a safe fallback when the single-plugin route is unavailable.
        const response = await getPlugins(requestLocale)
        const detail = response.plugins?.find((plugin) => plugin.id === pluginId)
        if (!stillCurrent()) return
        if (detail) {
          recordMetadataStatus(detail, statusTicket)
          const saved = confirmedAutoStart.get(pluginId)
          pluginDetails.value = { ...pluginDetails.value, [pluginId]: saved && saved.seq > savesBefore
            ? withConfirmedAutoStart(detail, saved.value) : detail }
        } else if (pluginId in pluginDetails.value) {
          const rest = { ...pluginDetails.value }
          delete rest[pluginId]
          pluginDetails.value = rest
        }
      }
    })().finally(() => {
      if (pendingFetchDetails.get(pluginId) === request) pendingFetchDetails.delete(pluginId)
    })
    pendingFetchDetails.set(pluginId, request)
    return request
  }

  // Navigation serves a cached detail immediately and revalidates it without
  // unmounting editors. Registry reconciliation also revalidates loaded details.
  async function ensurePlugin(pluginId: string) {
    const cached = pluginDetails.value[pluginId]
    if (cached) {
      fetchPluginDetail(pluginId).catch(err => console.warn(`Failed to revalidate plugin ${pluginId}:`, err))
      return cached
    }
    let current = fetchPluginDetail(pluginId)
    await current
    // A locale refresh may have replaced the request while this one was in flight.
    for (;;) {
      const pending = pendingFetchDetails.get(pluginId)
      if (!pending || pending === current) break
      current = pending
      await current
    }
    return pluginDetails.value[pluginId] || null
  }

  function invalidateDetail(pluginId: string) {
    fetchDetailSeq.set(pluginId, (fetchDetailSeq.get(pluginId) || 0) + 1)
    pendingFetchDetails.delete(pluginId)
  }

  function prunePluginCaches(liveIds: ReadonlySet<string>, removalTicket: number) {
    const ids = new Set([
      ...pluginSummaries.value.map(plugin => plugin.id),
      ...Object.keys(pluginDetails.value), ...pendingFetchDetails.keys(),
      ...Object.keys(pluginStatuses.value), ...Object.keys(metadataStatuses.value),
    ])
    let dropped = false
    for (const id of ids) {
      if (liveIds.has(id)) continue
      invalidateDetail(id)
      // Leave a ticket tombstone so a pre-removal status response cannot bring
      // back a cached runtime state for a later installation under the same ID.
      runtimeStatusTickets.set(id, Math.max(removalTicket, runtimeStatusTickets.get(id) ?? 0))
      delete pluginStatuses.value[id]
      delete metadataStatuses.value[id]
      dropped = true
    }
    if (!dropped) return
    pluginDetails.value = Object.fromEntries(
      Object.entries(pluginDetails.value).filter(([id]) => liveIds.has(id)),
    )
  }

  function getPluginById(pluginId: string) {
    return resolvePluginById(pluginId)
  }

  async function refreshLoadedPluginData(options: RegistrySyncOptions = {}) {
    const tasks: Promise<unknown>[] = []
    if (pluginSummarySnapshotLoaded.value) {
      tasks.push(fetchPluginSummaries(true, options))
    }
    // Include requests that have not landed yet. A locale switch otherwise
    // leaves that response free to publish the previous language.
    const detailIds = new Set([
      ...Object.keys(pluginDetails.value),
      ...pendingFetchDetails.keys(),
    ])
    for (const id of detailIds) {
      tasks.push(fetchPluginDetail(id, true))
    }
    if (tasks.length === 0) {
      tasks.push(fetchPluginSummaries(true, options))
    }
    // One failed detail must not release the refresh button while other loaded
    // details are still updating. Callers still receive a rejection, including
    // how many subrequests succeeded when the refresh only partially failed.
    const results = await Promise.allSettled(tasks)
    const failed = results.find((result) => result.status === 'rejected')
    if (failed?.status === 'rejected') {
      const successfulRequests = results.filter((result) => result.status === 'fulfilled').length
      if (successfulRequests > 0) throw new PluginDataRefreshError(failed.reason, successfulRequests)
      throw failed.reason
    }
  }

  async function syncRegistryAndFetchSummaries(options: RegistrySyncOptions = {}): Promise<RegistrySyncResult> {
    const installationSignature = () => JSON.stringify(pluginSummaries.value
      .map(plugin => ({ id: plugin.id, version: plugin.version, source: plugin.install_source ?? null }))
      .sort((left, right) => left.id.localeCompare(right.id)))
    const previousInstallation = installationSignature()
    const loadedDetailIds = new Set([
      ...Object.keys(pluginDetails.value), ...pendingFetchDetails.keys(),
    ])
    // Reads started before this reconciliation describe the previous install.
    const syncSeq = ++fetchSummariesSeq
    pendingFetchSummaries = null
    pendingFetchSummariesLocale = null
    for (const id of loadedDetailIds) {
      invalidateDetail(id)
    }
    let summariesUpdated = false
    const syncTask = refreshRegistrySummaries(options)
    const syncCompletion = syncTask.then(
      () => undefined,
      (err) => {
        if (fetchSummariesSeq === syncSeq) {
          latestSummariesRefresh = { seq: syncSeq, status: 'failed', error: err }
        }
        throw err
      },
    )
    // Prevent unhandled rejection on the derived promise when no superseded
    // caller awaits it; callers that do await syncCompletion still observe errors.
    syncCompletion.catch(() => {})
    if (fetchSummariesSeq === syncSeq) {
      latestSummariesRefresh = { seq: syncSeq, status: 'pending', promise: syncCompletion }
    }
    try {
      const result = await syncTask
      summariesUpdated = true
      return result
    } finally {
      // Installed state must stop being fresh as soon as registry reconciliation
      // ends, independent of slow/unavailable detail endpoints. Read-only list
      // refreshes can reuse the projection when identity/version/source match.
      if (!summariesUpdated || options.invalidateInstalled !== false
        || previousInstallation !== installationSignature()) {
        registryRevision.value += 1
      }
      const liveIds = summariesUpdated ? new Set(pluginSummaries.value.map(plugin => plugin.id)) : null
      const detailIds = new Set([
        ...loadedDetailIds, ...Object.keys(pluginDetails.value), ...pendingFetchDetails.keys(),
      ])
      void Promise.allSettled([...detailIds]
        .filter(id => !liveIds || liveIds.has(id))
        .map(id => fetchPluginDetail(id, true))).then((results) => {
        for (const outcome of results) {
          if (outcome.status === 'rejected') {
            console.warn('Failed to revalidate plugin detail after registry sync:', outcome.reason)
          }
        }
      })
    }
  }

  async function refreshRegistrySummaries(options: RegistrySyncOptions): Promise<RegistrySyncResult> {
    let result: RegistrySyncResult
    try {
      const response = await refreshPluginsRegistry(
        options.preserveMessagesOn404 ? { preserveMessagesOn404: true } : undefined,
      )
      result = { registryRefreshed: true, warningMessage: null }
      if (response.success === false) {
        const firstFailure = response.failed[0]
        const target = firstFailure?.plugin_id || firstFailure?.config_path
        result.warningMessage = !target
          ? i18n.global.t('messages.pluginListRefreshPartialUnknown')
          : response.failed.length > 1
            ? i18n.global.t('messages.pluginListRefreshPartialMultiple', { count: response.failed.length, target, error: firstFailure.error })
            : i18n.global.t('messages.pluginListRefreshPartial', { target, error: firstFailure.error })
      }
    } catch (err) {
      const status = responseStatus(err)
      if (status !== 401 && status !== 403 && status !== 404) throw err
      result = {
        registryRefreshed: false,
        warningMessage: status === 403
          ? i18n.global.t('messages.pluginListRefreshForbidden')
          : status === 404 ? i18n.global.t('messages.resourceNotFound') : i18n.global.t('messages.pluginListRefreshUnauthenticated'),
      }
    }
    await fetchPluginSummaries(true, options)
    pluginListRegistrySynced.value = true
    return result
  }

  async function ensurePluginListRegistrySynced(): Promise<RegistrySyncResult | null> {
    if (pluginListRegistrySynced.value) {
      return null
    }
    if (pendingPluginListRegistrySync) {
      return pendingPluginListRegistrySync
    }
    pendingPluginListRegistrySync = syncRegistryAndFetchSummaries().finally(() => {
      pendingPluginListRegistrySync = null
    })
    return pendingPluginListRegistrySync
  }

  function supersededStatusResult(ticket: number): PluginStatusRefreshResult {
    // A lifecycle caller can ignore its follow-up failure. Do not let that
    // silence the feedback of a refresh it replaced, or assume a pending query
    // will succeed. No extra request or unbounded wait is needed to decide.
    return latestStatusRefresh.ticket > ticket && latestStatusRefresh.applied ? 'superseded' : 'failed'
  }

  // Explicit refresh callers distinguish a failed refresh from a request
  // superseded by a confirmed, successfully applied replacement.
  async function fetchPluginStatus(pluginId?: string, force = false): Promise<PluginStatusRefreshResult> {
    if (pluginId) {
      // A single-plugin mutation makes any in-flight full snapshot stale.
      fetchStatusSeq += 1
      pendingFetchStatus = null
      pluginStatusSnapshotLoaded.value = false
    }
    // 只对全量状态请求做防抖（单个插件状态请求不做限制）
    if (!pluginId && pendingFetchStatus && !force) {
      return pendingFetchStatus
    }
    const statusTicket = ++statusReadSequence
    latestStatusRefresh = { ticket: statusTicket, applied: false }
    
    // 设置超时自动清理（仅对全量请求）
    let timeoutId: ReturnType<typeof setTimeout> | null = null
    let finishTimeout: ((result: PluginStatusRefreshResult) => void) | null = null
    let expired = false
    const seq = !pluginId ? ++fetchStatusSeq : 0
    if (!pluginId) {
      timeoutId = setTimeout(() => {
        expired = true
        const superseded = seq !== fetchStatusSeq
        if (seq === fetchStatusSeq && pendingFetchStatus) {
          console.warn('[Plugin Store] fetchPluginStatus timeout, clearing pending request')
          fetchStatusSeq += 1
          pendingFetchStatus = null
        }
        // A forced refresh may replace this request, but its original callers
        // still need a bounded completion without invalidating the replacement.
        finishTimeout?.(superseded ? supersededStatusResult(statusTicket) : 'failed')
      }, REQUEST_TIMEOUT)
    }
    
    const doFetch = async (): Promise<PluginStatusRefreshResult> => {
      try {
        const response = await getPluginStatus(pluginId)
        if (expired) return supersededStatusResult(statusTicket)
        if (pluginId) {
          // Before the staleness check: a running that lost the race to a newer
          // stop still ends older pending metadata (it only records a ticket).
          noteRuntimeStatus(pluginId, response as PluginStatusData, statusTicket)
          if (statusTicket < (runtimeStatusTickets.get(pluginId) ?? 0)) return supersededStatusResult(statusTicket)
          if (reportedStatus(response)) {
            runtimeStatusTickets.set(pluginId, statusTicket)
            pluginStatuses.value = { ...pluginStatuses.value, [pluginId]: response as PluginStatusData }
          }
        } else {
          const incoming = (response as { plugins: Record<string, PluginStatusData> }).plugins || {}
          // Record running observations even when a newer status request owns the snapshot.
          for (const [id, status] of Object.entries(incoming)) {
            noteRuntimeStatus(id, status, statusTicket)
          }
          if (seq !== fetchStatusSeq) return supersededStatusResult(statusTicket)

          const next = { ...pluginStatuses.value }
          for (const id of new Set([...Object.keys(next), ...Object.keys(incoming)])) {
            if (statusTicket < (runtimeStatusTickets.get(id) ?? 0)) continue
            if (reportedStatus(incoming[id])) {
              runtimeStatusTickets.set(id, statusTicket)
              next[id] = incoming[id]!
            } else if (!(id in incoming)) {
              runtimeStatusTickets.set(id, statusTicket)
              delete next[id]
            }
          }
          pluginStatuses.value = next
          pluginStatusSnapshotLoaded.value = true
          pluginStatusFetchedAt.value = Date.now()
        }
        if (latestStatusRefresh.ticket === statusTicket) latestStatusRefresh.applied = true
        return 'applied'
      } catch (err) {
        if ((!pluginId && seq !== fetchStatusSeq)
          || (pluginId && statusTicket < (runtimeStatusTickets.get(pluginId) ?? 0))) return supersededStatusResult(statusTicket)
        console.error('Failed to fetch plugin status:', err)
        return 'failed'
      } finally {
        if (timeoutId) clearTimeout(timeoutId)
        if (!pluginId && seq === fetchStatusSeq) {
          pendingFetchStatus = null
        }
      }
    }
    
    if (!pluginId) {
      const timeout = new Promise<PluginStatusRefreshResult>((resolve) => { finishTimeout = resolve })
      pendingFetchStatus = Promise.race([doFetch(), timeout])
      return pendingFetchStatus
    } else {
      return doFetch()
    }
  }

  async function ensurePluginStatus(maxAgeMs = PLUGIN_SNAPSHOT_MAX_AGE) {
    if (pluginStatusSnapshotLoaded.value && Date.now() - pluginStatusFetchedAt.value < maxAgeMs) return 'applied' as const
    return fetchPluginStatus()
  }

  /**
   * Refresh the server-owned config application state. A missing endpoint or
   * malformed response leaves the window-local hint untouched for compatibility
   * with older plugin servers. Matched/not-running are the only states that clear
   * a hint; pending/unknown keep it visible.
   */
  async function syncPluginApplicationState(
    pluginId: string,
    expectedRevision = pendingReloadRevision(pluginId),
    legacyLifecycleApplied = false,
  ): Promise<boolean> {
    const requestSeq = (applicationStateQuerySeq.get(pluginId) ?? 0) + 1
    applicationStateQuerySeq.set(pluginId, requestSeq)
    const canApplyResponse = () => {
      const appliedSeq = applicationStateAppliedSeq.get(pluginId) ?? 0
      if (requestSeq < appliedSeq) return false
      applicationStateAppliedSeq.set(pluginId, requestSeq)
      return true
    }
    let raw: unknown
    try {
      raw = await getPluginConfigApplicationState(pluginId)
    } catch (error) {
      const status = responseStatus(error)
      // Older plugin servers do not expose application-state. A successful
      // lifecycle operation is the only compatibility evidence available there;
      // network errors remain conservative and keep the hint visible.
      if (
        legacyLifecycleApplied &&
        (status === 404 || status === 405) &&
        !readErrorCode(error as AxiosError)
      ) {
        if (!canApplyResponse()) return false
        return setPendingReload(pluginId, false, expectedRevision)
      }
      return false
    }
    if (!raw || typeof raw !== 'object') return false
    const state = raw as { plugin_id?: unknown; config_state?: unknown }
    if (
      state.plugin_id !== pluginId ||
      state.config_state !== 'matched' &&
        state.config_state !== 'pending' &&
        state.config_state !== 'not_running' &&
        state.config_state !== 'unknown'
    ) {
      return false
    }
    if (!canApplyResponse()) return false
    const pending = state.config_state === 'pending' || state.config_state === 'unknown'
    if (pending) {
      if (!hasPendingReload(pluginId)) setPendingReload(pluginId, true, expectedRevision)
    } else {
      // A save that landed while this query was in flight wins over an older
      // matched response, just like the previous local revision guard.
      setPendingReload(pluginId, false, expectedRevision)
    }
    return true
  }

  function hasInFlightStartAfter(pluginId: string, stopSeq: number): boolean {
    const inFlight = activeStartOrReloadSeqs.get(pluginId)
    if (!inFlight) return false
    for (const seq of inFlight) {
      if (seq > stopSeq) return true
    }
    return false
  }

  function hasPendingOrConfirmedStartAfter(pluginId: string, stopSeq: number): boolean {
    if ((latestConfirmedStartOrReloadSeq.get(pluginId) ?? 0) > stopSeq) return true
    return hasInFlightStartAfter(pluginId, stopSeq)
  }

  function clearStaleStandbyMetadata(pluginId: string): void {
    const currentMetaStatus =
      metadataStatuses.value[pluginId]?.status
      || pluginDetails.value[pluginId]?.status
      || pluginSummaries.value.find(item => item.id === pluginId)?.status
    if (currentMetaStatus === 'standby') {
      const stopTicket = ++statusReadSequence
      metadataStatuses.value = {
        ...metadataStatuses.value,
        [pluginId]: { status: StatusEnum.STOPPED, ticket: stopTicket },
      }
    }
  }

  function trackStartOrReload(pluginId: string): number {
    const seq = ++lifecycleMutationSeq
    let inFlight = activeStartOrReloadSeqs.get(pluginId)
    if (!inFlight) {
      inFlight = new Set<number>()
      activeStartOrReloadSeqs.set(pluginId, inFlight)
    }
    inFlight.add(seq)
    return seq
  }

  function finishStartOrReload(pluginId: string, seq: number, succeeded: boolean): void {
    const inFlight = activeStartOrReloadSeqs.get(pluginId)
    if (inFlight) {
      inFlight.delete(seq)
      if (inFlight.size === 0) activeStartOrReloadSeqs.delete(pluginId)
    }
    if (succeeded) {
      latestConfirmedStartOrReloadSeq.set(
        pluginId,
        Math.max(seq, latestConfirmedStartOrReloadSeq.get(pluginId) ?? 0),
      )
      const deferred = deferredStopInvalidation.get(pluginId)
      if (deferred && seq > deferred.stopSeq) {
        deferredStopInvalidation.delete(pluginId)
      }
    } else {
      const deferred = deferredStopInvalidation.get(pluginId)
      if (deferred && !hasPendingOrConfirmedStartAfter(pluginId, deferred.stopSeq)) {
        deferredStopInvalidation.delete(pluginId)
        if ((metadataStatuses.value[pluginId]?.ticket ?? 0) <= deferred.metadataTicket) {
          clearStaleStandbyMetadata(pluginId)
        }
      }
    }
  }

  async function start(pluginId: string, options: PluginMutationOptions = {}) {
    const mutationSeq = trackStartOrReload(pluginId)
    const pendingRevision = pendingReloadRevision(pluginId)
    let result: Awaited<ReturnType<typeof startPlugin>>
    try {
      result = await startPlugin(pluginId)
    } catch (err) {
      finishStartOrReload(pluginId, mutationSeq, false)
      throw err
    }
    finishStartOrReload(pluginId, mutationSeq, true)
    // The server knows which effective config the host actually loaded. Keep the
    // in-memory flag only as a compatibility fallback for older servers.
    await syncPluginApplicationState(
      pluginId,
      pendingRevision,
      result.success === true && result.already_running !== true,
    )
    if (options.refresh !== false) await refreshAfterMutation(pluginId)
  }

  async function stop(pluginId: string, options: PluginMutationOptions = {}) {
    const mutationSeq = ++lifecycleMutationSeq
    const pendingRevision = pendingReloadRevision(pluginId)
    await stopPlugin(pluginId)
    // Invalidate stale standby metadata immediately after stop succeeds so a
    // failed follow-up metadata refresh cannot leave the UI showing "standby"
    // or counting it as running. If a newer start/reload is still in flight,
    // arm a one-shot deferred invalidation bounded to the current metadata ticket;
    // any newer confirmed start/reload or fresher metadata refresh clears it.
    if ((latestConfirmedStartOrReloadSeq.get(pluginId) ?? 0) > mutationSeq) {
      // A newer start/reload already succeeded; do not clobber or defer.
    } else if (hasInFlightStartAfter(pluginId, mutationSeq)) {
      const prev = deferredStopInvalidation.get(pluginId)
      if (!prev || mutationSeq >= prev.stopSeq) {
        deferredStopInvalidation.set(pluginId, {
          stopSeq: mutationSeq,
          metadataTicket: metadataStatuses.value[pluginId]?.ticket ?? 0,
        })
      }
    } else {
      deferredStopInvalidation.delete(pluginId)
      clearStaleStandbyMetadata(pluginId)
    }
    await syncPluginApplicationState(pluginId, pendingRevision)
    if (options.refresh !== false) await refreshAfterMutation(pluginId)
  }

  async function setAutoStart(pluginId: string, autoStart: boolean, options: PluginMutationOptions = {}) {
    const result = await setPluginAutoStart(pluginId, autoStart)
    // Publish the confirmed value right away. refreshAfterMutation swallows a
    // failed refetch, and the switch reads the cached detail first, so it
    // would otherwise keep showing the old preference after a success toast.
    const saved = typeof result?.auto_start === 'boolean' ? result.auto_start : autoStart
    // Initial detail and summary loads still land with the confirmed preference
    // overlaid; dropping them could leave the view empty if revalidation fails.
    confirmedAutoStart.set(pluginId, { value: saved, seq: ++autoStartSaveSeq })
    const detail = pluginDetails.value[pluginId]
    if (detail) {
      pluginDetails.value = { ...pluginDetails.value, [pluginId]: withConfirmedAutoStart(detail, saved) }
    }
    pluginSummaries.value = pluginSummaries.value.map(item => (
      item.id === pluginId ? withConfirmedAutoStart(item, saved) : item
    ))
    if (options.refresh !== false) {
      const tasks: Promise<unknown>[] = [fetchPluginSummaries()]
      if (detail || pendingFetchDetails.has(pluginId)) tasks.push(fetchPluginDetail(pluginId))
      // This preference does not change process status or other plugins' details.
      // Keep the confirmed state even if either revalidation fails.
      await Promise.allSettled(tasks)
    }
  }

  async function reload(pluginId: string, options: PluginMutationOptions = {}) {
    const mutationSeq = trackStartOrReload(pluginId)
    const pendingRevision = pendingReloadRevision(pluginId)
    let result: Awaited<ReturnType<typeof reloadPlugin>>
    try {
      result = await reloadPlugin(pluginId)
    } catch (err) {
      finishStartOrReload(pluginId, mutationSeq, false)
      throw err
    }
    finishStartOrReload(pluginId, mutationSeq, true)
    await syncPluginApplicationState(pluginId, pendingRevision, result.success === true)
    if (options.refresh !== false) await refreshAfterMutation(pluginId)
  }

  async function reloadAll(options: PluginMutationOptions = {}) {
    // The bulk endpoint restarts every plugin it reports back, so those hosts match their
    // saved configuration again and the flags have to go with it. Capture the revisions
    // first for the same reason as the single-plugin path: a profile write that lands during
    // the request describes a configuration the restarted host cannot have read. The flagged
    // plugins are included because the server restarts hosts from its own running set, which
    // can be ahead of (or behind) the list this window last loaded.
    const baseline = [
      ...new Set([...pluginSummaries.value.map((p) => p.id), ...pendingReloadPlugins()]),
    ]
    const baselineIds = new Set(baseline)
    const revisions = pendingReloadRevisionSnapshot()
    for (const id of baseline) revisions.set(id, pendingReloadRevision(id))
    const result = await reloadAllPlugins()
    await Promise.all(result.reloaded.map(async (pluginId) => {
      // Unknown plugins still receive a revision fence. A save during the bulk
      // request must not be hidden by a matched response based on old config.
      const revision = revisions.get(pluginId) ?? 0
      await syncPluginApplicationState(pluginId, revision, baselineIds.has(pluginId))
    }))
    // The reload already happened; a follow-up refresh that fails or times out must not
    // turn its result into a failure for the caller.
    if (options.refresh !== false) {
      try {
        await fetchPluginStatus()
        await refreshLoadedPluginData()
      } catch (err) {
        console.warn('Failed to refresh plugin data after reloading all plugins:', err)
      }
    }
    return result
  }

  // The mutation already succeeded; a failed follow-up refresh must not be
  // reported to the caller as a failed start/stop/reload.
  async function refreshAfterMutation(pluginId: string) {
    announcePluginRuntimeChange(pluginId)
    await fetchPluginStatus(pluginId)
    try {
      await refreshLoadedPluginData()
    } catch (err) {
      console.warn('Failed to refresh plugin data after mutation:', err)
    }
  }

  return {
    // 状态
    pluginSummaries,
    pluginDetails,
    pluginStatuses,
    pluginSummariesWithStatus,
    getPluginById,
    pluginListRegistrySynced,
    registryRevision,
    pluginSummarySnapshotLoaded,
    pluginStatusSnapshotLoaded,
    // 操作
    fetchPluginSummaries,
    ensurePluginSummaries,
    fetchPluginDetail,
    ensurePlugin,
    refreshLoadedPluginData,
    syncRegistryAndFetchSummaries,
    ensurePluginListRegistrySynced,
    fetchPluginStatus,
    ensurePluginStatus,
    start,
    stop,
    reload,
    reloadAll,
    setAutoStart,
  }
})
