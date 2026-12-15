import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import { messageKeyReady } from '@/i18n'
import type { MarketPlugin } from '@/api/market'
import { fetchBridge, readErrorCode } from '@/api/marketBridge'
import type { MarketWorkbenchItem } from '@/composables/useMarketWorkbench'
import { useGithubMirrorSource } from '@/composables/useGithubMirrorSource'
import {
  useMarketInstallTaskStore,
  type MarketInstallContext,
  type MarketInstallMode,
  type MarketInstallOwner,
  type StoredMarketTask,
  type TrackOutcome,
} from '@/stores/marketInstallTask'
import { useMarketInstalledStore } from '@/stores/marketInstalled'
import { usePluginStore } from '@/stores/plugin'
import { usePluginUpdatesStore } from '@/stores/pluginUpdates'
import { confirmBuiltinOverride, confirmManualTakeover } from '@/utils/confirmBuiltinOverride'
import { extractInstalledPluginId, type ResolvedInstallPayload } from '@/utils/marketHandoff'
import {
  extractRepoPluginId,
  localPluginIdentityKeys,
  marketLocalIdentityKeys,
} from '@/utils/marketPluginIdentity'
import { narrowMarketChannel } from '@/utils/narrowChannel'
import { forgetHandoff, saveHandoff, type MarketSubmission } from '@/utils/marketInstallRecovery'
import { usePausedMarketTasks } from '@/stores/pausedMarketTasks'
import { resolvePluginInstallErrorKey } from '@/utils/pluginInstallError'
import { notifyPluginInstallOutcome } from '@/utils/pluginInstallResult'

export interface UseMarketInstallFlowOptions {
  owner: MarketInstallOwner
  getLocalInstalledVersion: (plugin: MarketPlugin | MarketWorkbenchItem) => string | undefined
  onInstalled?: (info: {
    plugin?: MarketPlugin | MarketWorkbenchItem
    mode: MarketInstallMode
    installedPluginId: string | null
    hadWarnings: boolean
  }) => void | Promise<void>
  onSyncAfterInstall?: () => Promise<void>
  onPlanChanged?: (context: MarketInstallContext, historical?: boolean) => void
  canInstallAfterRecovery?: (plugin: MarketPlugin | MarketWorkbenchItem) => boolean
}

// A lost response does not imply that the install was rejected.
const TRANSPORT_THROWS = { throwOnTransportError: true } as const
const NOTICE_ONLY_OUTCOMES = new Set(['market.installTaskLost', 'market.pairRequired'])

function resolveExpectedTomlId(plugin: Pick<MarketPlugin, 'slug' | 'github_repo'>): string | null {
  return extractRepoPluginId(plugin.github_repo) || plugin.slug || null
}

function findMatchingLocalPluginId(
  candidate: string | null | undefined,
  summaries: ReadonlyArray<{ id: string }>,
): string | null {
  const trimmed = candidate?.trim()
  if (!trimmed) return null
  const exact = summaries.find((item) => item.id === trimmed)
  if (exact) return exact.id
  const normalized = trimmed.toLowerCase()
  const matched = summaries.find((item) => item.id.toLowerCase() === normalized)
  return matched ? matched.id : null
}

export function useMarketInstallFlow(options: UseMarketInstallFlowOptions) {
  const { owner } = options
  const { t } = useI18n()
  const pluginStore = usePluginStore()
  const marketInstalled = useMarketInstalledStore()
  const pluginUpdates = usePluginUpdatesStore()
  const installTask = useMarketInstallTaskStore()
  const paused = usePausedMarketTasks()
  const { ensureDownloadPreferences } = useGithubMirrorSource()

  const installTaskDialogVisible = ref(false)
  const installTaskDialogShown = ref(false)
  const marketInstallBusy = ref(false)
  const submitting = ref<MarketInstallContext | null>(null)
  const submissionIssue = ref<{
    context: MarketInstallContext
    message: string
    pending?: MarketSubmission
    manualUrl?: string
  } | null>(null)
  let failedRequestId: string | undefined
  const installingId = ref<string | null>(null)
  const upgradingId = ref<string | number | null>(null)

  const showInstallResumeBar = computed(() => (
    installTask.running
    && installTask.owner === owner
    && !installTaskDialogVisible.value
    && !!installTask.taskId
  ))

  watch(() => installTask.owner, (ownerNow) => {
    if (ownerNow && ownerNow !== owner) installTaskDialogVisible.value = false
  })

  watch(installTaskDialogVisible, (visible) => {
    if (visible) installTaskDialogShown.value = true
  })

  watch(
    () => [installTaskDialogShown.value, installTask.reservation, installTask.done] as const,
    ([shown, reservation, done]) => {
      if (!shown && done && reservation !== owner && typeof installTask.dismiss === 'function') {
        installTask.dismiss(owner)
      }
    },
  )

  const installTaskTitle = computed(() => {
    const name = installTask.context?.name || ''
    const mode = installTask.context?.mode
    const replacing = !!mode && mode !== 'install'
    if (installTask.task?.status === 'failed') {
      return t(replacing ? 'market.installFailedTitleUpgrade' : 'market.installFailedTitle', { name })
    }
    if (replacing) return t('market.installDialogTitleUpgrade', { name })
    return t('market.installDialogTitle', { name })
  })

  const installResumeText = computed(() => {
    if (installTask.overtime) return t('market.installTakingLonger')
    const name = installTask.context?.name || ''
    const stage = t(installTask.stageLabelKey)
    return name ? `${name} · ${stage}` : stage
  })

  function closeInstallTaskDialog(): void {
    installTaskDialogVisible.value = false
  }

  function onInstallTaskDialogClosed(): void {
    installTaskDialogShown.value = false
    if (failedRequestId) {
      forgetHandoff(failedRequestId, owner)
      failedRequestId = undefined
    }
  }

  async function handleCancelInstall(): Promise<void> {
    const result = await installTask.cancel(owner)
    if (result === 'unpaired') ElMessage.warning(t('market.pairRequired'))
    else if (result === 'failed') ElMessage.warning(t('market.cancelInstallUnknown'))
    else if (result !== 'ok') ElMessage.warning(t('market.cancelInstallUnavailable'))
  }

  async function resolveApiErrorMessage(payload: unknown, fallbackKey = 'market.installFailed'): Promise<string> {
    const code = readErrorCode(payload)
    return code ? t(await messageKeyReady(resolvePluginInstallErrorKey(code))) : t(fallbackKey)
  }

  function marketInstallContext(
    plugin: MarketPlugin | MarketWorkbenchItem,
    mode: MarketInstallMode,
  ): MarketInstallContext {
    return {
      pluginId: String(plugin.id),
      name: plugin.name,
      mode,
      channel: narrowMarketChannel(plugin.latest_channel) === 'beta' ? 'beta' : 'stable',
      fromVersion: options.getLocalInstalledVersion(plugin) || null,
      toVersion: plugin.version || null,
    }
  }

  function resolveInstalledLocalPluginId(
    plugin: MarketPlugin | MarketWorkbenchItem,
    rawInstalledId: string | null,
    beforeIds: ReadonlySet<string>,
  ): string | null {
    const summaries = pluginStore.pluginSummariesWithStatus
    const fromRaw = findMatchingLocalPluginId(rawInstalledId, summaries)
    if (fromRaw) return fromRaw

    const installedStateId = typeof marketInstalled.getInstalledState === 'function'
      ? marketInstalled.getInstalledState(plugin)?.plugin_id
      : undefined
    const fromInstalledState = findMatchingLocalPluginId(installedStateId, summaries)
    if (fromInstalledState) return fromInstalledState

    const expectedKeys = new Set(marketLocalIdentityKeys(plugin))
    if (expectedKeys.size > 0) {
      for (const summary of summaries) {
        const summaryKeys = localPluginIdentityKeys([summary])
        for (const key of expectedKeys) {
          if (summaryKeys.has(key)) return summary.id
        }
      }
    }

    const added = summaries.filter((item) => !beforeIds.has(item.id))
    if (added.length === 1) return added[0]!.id

    return rawInstalledId || installedStateId?.trim() || null
  }

  async function reconcileSuccessfulInstall(
    context: MarketInstallContext,
    resultPayload: unknown,
    plugin?: MarketPlugin | MarketWorkbenchItem,
    beforeIds?: ReadonlySet<string>,
  ): Promise<void> {
    const { name, mode } = context
    const rawInstalledId = extractInstalledPluginId(resultPayload)
    const outcome = notifyPluginInstallOutcome(
      {
        install_source_warning: (resultPayload as { install_source_warning?: string | null } | null)?.install_source_warning
          ?? installTask.task?.install_source_warning,
        rollback_status: (resultPayload as { rollback_status?: string | null } | null)?.rollback_status
          ?? installTask.task?.result?.rollback_status,
      },
      t,
      ElMessage,
      {
        plugin: name,
        successMessage: mode === 'install'
          ? t('market.installSuccess', { name })
          : t('market.upgradeSuccess', { name }),
      },
    )

    if (typeof pluginStore.syncRegistryAndFetchSummaries === 'function') {
      await pluginStore.syncRegistryAndFetchSummaries({ invalidateInstalled: true }).catch(() => undefined)
    }
    if (owner === 'handoff') {
      await pluginStore.fetchPluginStatus(undefined, true).catch(() => undefined)
      await marketInstalled.ensureFresh({ force: true }).catch(() => undefined)
    }
    if (options.onSyncAfterInstall) {
      await options.onSyncAfterInstall().catch(() => undefined)
    }
    if (typeof pluginUpdates.check === 'function') {
      void pluginUpdates.check({ force: true })
    }

    if (!options.onInstalled) return
    const installedPluginId = plugin && beforeIds
      ? resolveInstalledLocalPluginId(plugin, rawInstalledId, beforeIds)
      : rawInstalledId
    const hadWarnings = outcome.level !== 'success' || outcome.warnings.length > 0
    await options.onInstalled?.({ plugin, mode, installedPluginId, hadWarnings })
  }

  async function runInstallTask(
    taskIdValue: string,
    context: MarketInstallContext,
    plugin?: MarketPlugin | MarketWorkbenchItem,
    beforeIds?: ReadonlySet<string>,
  ) {
    // The Market page displays progress on its tile. External links use the dialog.
    if (owner === 'handoff') installTaskDialogVisible.value = true
    const outcome = await installTask.track(taskIdValue, context, owner, !plugin)
    if (outcome.superseded) {
      installTaskDialogVisible.value = false
      await pluginStore.syncRegistryAndFetchSummaries({ invalidateInstalled: true }).catch(() => undefined)
      await marketInstalled.ensureFresh({ force: true })
      ElMessage.warning(t('market.previousInstallChanged'))
      options.onPlanChanged?.(context, true)
      return outcome
    }
    if (outcome.errorCode === 'plugin_upgrade_plan_changed') {
      if (options.onPlanChanged) options.onPlanChanged(context)
      else await marketInstalled.ensureFresh({ force: true })
    }
    if (outcome.refused) {
      installTaskDialogVisible.value = false
      ElMessage.warning(t('market.installAlreadyRunning'))
      return outcome
    }
    if (outcome.trackingLost) {
      installTaskDialogVisible.value = false
      ElMessage.warning(t(outcome.errorKey || 'market.submissionUnknown'))
    } else if (outcome.ok) {
      await reconcileSuccessfulInstall(context, installTask.task?.result, plugin, beforeIds)
    } else if (outcome.canceled) {
      ElMessage.info(t('market.installCancelled'))
    } else if (outcome.aborted) {
      // Dialog closed mid-install: task continues server-side and remains reachable via resume bar.
    } else if (owner === 'handoff') {
      // A silent failure needs an acknowledgement, even after the originating view was left.
      installTaskDialogVisible.value = true
    } else if (outcome.errorKey && NOTICE_ONLY_OUTCOMES.has(outcome.errorKey)) {
      ElMessage.warning(t(outcome.errorKey))
    } else {
      ElMessage.error(t(outcome.errorKey || 'market.installFailed'))
    }
    return outcome
  }

  async function confirmSpecialUpgradeMode(
    plugin: MarketPlugin | MarketWorkbenchItem,
    mode: MarketInstallMode,
    installRequest: Record<string, unknown>,
    effectiveSource?: string,
  ): Promise<boolean> {
    let endpoint = ''
    if (mode === 'override_builtin') {
      endpoint = '/market/override-confirmation'
    } else if (mode === 'upgrade' && effectiveSource === 'manual') {
      endpoint = '/market/takeover-confirmation'
    } else {
      return true
    }

    const confirmationResponse = await fetchBridge(endpoint, {
      method: 'POST',
      signal: AbortSignal.timeout(8000),
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(installRequest),
    }, TRANSPORT_THROWS)
    if (!confirmationResponse) {
      ElMessage.warning(t('market.pairRequired'))
      return false
    }
    if (!confirmationResponse.ok) {
      const error = await confirmationResponse.json().catch(() => ({}))
      ElMessage.error(await resolveApiErrorMessage(error))
      return false
    }
    const confirmation = await confirmationResponse.json() as {
      confirmation_token: string
      current_version: string
      target_version: string
    }
    const confirmed = mode === 'override_builtin'
      ? await confirmBuiltinOverride(t, {
        pluginName: plugin.name,
        currentVersion: confirmation.current_version,
        targetVersion: confirmation.target_version,
      })
      : await confirmManualTakeover(t, {
        pluginName: plugin.name,
        currentVersion: confirmation.current_version,
        targetVersion: confirmation.target_version,
      })
    if (!confirmed) return false
    installRequest.confirmation_token = confirmation.confirmation_token
    return true
  }

  function dismissSubmissionIssue(): void {
    const pending = submissionIssue.value?.pending
    if (pending) forgetHandoff(pending.requestId, owner)
    submissionIssue.value = null
  }

  async function followSubmission(
    submission: MarketSubmission,
    manualUrl?: string,
    plugin?: MarketPlugin | MarketWorkbenchItem,
    beforeIds?: ReadonlySet<string>,
  ): Promise<void> {
    const { requestId, context } = submission
    let id = submission.taskId
    if (!id) {
      const result = await fetchBridge('/market/tasks/by-request/' + requestId, {
        signal: AbortSignal.timeout(8000),
      }).catch(() => null)
      const body = result?.ok ? await result.json().catch(() => null) : null
      if (typeof body?.task_id !== 'string' || !/^[\w-]+$/.test(body.task_id)) {
        submissionIssue.value = { pending: submission, context, message: t('market.submissionUnknown'), manualUrl }
        return
      }
      id = body.task_id as string
    }
    submissionIssue.value = null
    submitting.value = null
    const pending = { ...submission, taskId: id }
    saveHandoff(pending, owner)
    const outcome = await runInstallTask(id, context, plugin, beforeIds)
    if (outcome.paused || outcome.superseded) {
      // Keep the original pointer if the independent record could not be written.
      if (!outcome.preserveRecovery) forgetHandoff(requestId, owner)
    } else if (outcome.trackingLost || outcome.aborted || outcome.refused) {
      submissionIssue.value = { pending, context, message: t(outcome.errorKey || 'market.submissionUnknown'), manualUrl }
    } else if (owner === 'handoff' && !outcome.ok && !outcome.canceled) {
      failedRequestId = requestId
    } else {
      forgetHandoff(requestId, owner)
    }
  }

  async function resumeSubmission(
    submission: MarketSubmission | StoredMarketTask | undefined = submissionIssue.value?.pending,
    canResume?: () => Promise<boolean>,
  ): Promise<TrackOutcome | undefined> {
    if (!submission || marketInstallBusy.value || !installTask.reserve(owner)) return
    marketInstallBusy.value = true
    try {
      if (canResume && !await canResume()) return
      if (!('requestId' in submission)) {
        return await runInstallTask(submission.taskId, submission.context)
      }
      submitting.value = submission.context
      await followSubmission(submission, submissionIssue.value?.manualUrl)
    } finally {
      submitting.value = null
      marketInstallBusy.value = false
      installTask.release(owner)
    }
  }

  async function submitMarketInstall(
    plugin: MarketPlugin | MarketWorkbenchItem,
    mode: MarketInstallMode,
    release: ResolvedInstallPayload | (() => Promise<ResolvedInstallPayload | null>),
    effectiveSource?: string,
  ): Promise<void> {
    if (marketInstallBusy.value || submissionIssue.value) {
      ElMessage.warning(t('market.installAlreadyRunning'))
      return
    }
    const context = marketInstallContext(plugin, mode)
    const existing = paused.findTarget(context.pluginId, context.toVersion, context.channel)
    if (existing) {
      if (installTask.running || installTask.reservation) {
        ElMessage.warning(t('market.installAlreadyRunning'))
        return
      }
      const outcome = await resumeSubmission(existing)
      // Only a fresh Install click can continue here. A manual status check
      // never submits anything, and replacements require a new decision.
      if (!outcome?.superseded || mode !== 'install' || marketInstalled.stale
        || !options.canInstallAfterRecovery?.(plugin)) return
    }
    marketInstallBusy.value = true
    const trackAsUpgrade = mode !== 'install'
    if (!installTask.reserve(owner)) {
      marketInstallBusy.value = false
      ElMessage.warning(t('market.installAlreadyRunning'))
      return
    }
    try {
      const payload = typeof release === 'function' ? await release() : release
      if (!payload) {
        ElMessage.warning(t('market.noDownloadUrl'))
        return
      }
      if (!payload.package_sha256) {
        ElMessage.error(t('market.installFailed'))
        return
      }
      if (trackAsUpgrade) upgradingId.value = plugin.id
      else installingId.value = String(plugin.id)

      try {
        await ensureDownloadPreferences()
      } catch {
        ElMessage.error(t('mirrorSource.saveFailed'))
        return
      }

      const beforeIds = options.onInstalled
        ? new Set(pluginStore.pluginSummariesWithStatus.map((item) => item.id))
        : undefined
      context.toVersion = payload.version
      const installRequest: Record<string, unknown> = {
        package_url: payload.package_url,
        canonical_package_url: payload.package_url,
        package_sha256: payload.package_sha256,
        payload_hash: payload.payload_hash,
        plugin_id: String(plugin.rawId),
        version: payload.version,
        channel: payload.channel,
        published_at: payload.published_at,
        expected_plugin_toml_id: resolveExpectedTomlId(plugin),
        // Capture the version at consent, before download preferences or
        // release resolution can yield to a replacement in another window.
        ...((mode === 'upgrade' || mode === 'reinstall') && effectiveSource === 'market'
          ? { expected_current_version: context.fromVersion ?? '' } : {}),
        mode,
        on_conflict: 'fail',
      }

      if (!(await confirmSpecialUpgradeMode(plugin, mode, installRequest, effectiveSource))) {
        return
      }

      const requestId = Array.from(crypto.getRandomValues(new Uint8Array(16)),
        (byte) => byte.toString(16).padStart(2, '0')).join('')
      const submission = { requestId, context }
      const manualUrl = mode === 'install' ? payload.package_url : undefined
      saveHandoff(submission, owner)
      submitting.value = context
      const res = await fetchBridge('/market/install', {
        method: 'POST',
        signal: AbortSignal.timeout(30000),
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...installRequest, client_request_id: requestId }),
      }, TRANSPORT_THROWS).catch(() => undefined)
      if (res === undefined || (res && (res.status >= 500 || res.status === 408))) {
        await followSubmission(submission, manualUrl, plugin, beforeIds)
        return
      }
      if (res?.ok) {
        const data = await res.json().catch(() => null)
        if (typeof data?.task_id === 'string' && /^[\w-]+$/.test(data.task_id)) {
          await followSubmission({ ...submission, taskId: data.task_id }, manualUrl, plugin, beforeIds)
          return
        }
        if (!data?.success && !extractInstalledPluginId(data)) {
          await followSubmission(submission, manualUrl, plugin, beforeIds)
          return
        }
        forgetHandoff(requestId, owner)
        await reconcileSuccessfulInstall(context, data, plugin, beforeIds)
        return
      }
      forgetHandoff(requestId, owner)
      if (!res || res.status === 403) {
        submissionIssue.value = { context, message: t('market.pairRequired') }
        return
      }
      const err = await res.json().catch(() => ({}))
      if (readErrorCode(err) === 'plugin_upgrade_plan_changed') {
        if (options.onPlanChanged) {
          ElMessage.warning(t('market.confirmationChanged'))
          options.onPlanChanged(context)
          return
        }
        await marketInstalled.ensureFresh({ force: true })
      }
      submissionIssue.value = {
        context,
        message: readErrorCode(err) === 'market_install_conflict'
          ? t('market.installAlreadyRunning') : await resolveApiErrorMessage(err),
      }
    } catch {
      submissionIssue.value = { context, message: t('market.installFailed') }
    } finally {
      submitting.value = null
      if (trackAsUpgrade) upgradingId.value = null
      else installingId.value = null
      marketInstallBusy.value = false
      installTask.release(owner)
    }
  }

  return {
    submitting,
    installTaskDialogShown,
    submissionIssue,
    dismissSubmissionIssue,
    resumeSubmission,
    installTask,
    installTaskDialogVisible,
    installTaskTitle,
    showInstallResumeBar,
    installResumeText,
    marketInstallBusy,
    installingId,
    upgradingId,
    submitMarketInstall,
    handleCancelInstall,
    closeInstallTaskDialog,
    onInstallTaskDialogClosed,
  }
}
