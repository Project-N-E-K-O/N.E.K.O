import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import { messageKeyReady } from '@/i18n'
import type { MarketPlugin } from '@/api/market'
import { fetchBridge, readErrorCode } from '@/api/marketBridge'
import { useGithubMirrorSource } from '@/composables/useGithubMirrorSource'
import { waitForSharedRequest } from '@/utils/waitForSharedRequest'
import {
  useMarketInstallTaskStore,
  type MarketInstallContext,
  type MarketInstallMode,
} from '@/stores/marketInstallTask'
import { useMarketInstalledStore, type InstalledMarketEntry } from '@/stores/marketInstalled'
import { usePluginStore } from '@/stores/plugin'
import { confirmBuiltinOverride, confirmManualTakeover } from '@/utils/confirmBuiltinOverride'
import { extractRepoPluginId } from '@/utils/marketPluginIdentity'
import type { ResolvedInstallPayload } from '@/utils/marketHandoff'
import { narrowMarketChannel } from '@/utils/narrowChannel'
import { resolvePluginInstallErrorKey } from '@/utils/pluginInstallError'
import { notifyPluginInstallOutcome } from '@/utils/pluginInstallResult'

interface UseMarketInstallFlowOptions {
  onInstalled: (hadWarnings: boolean) => void
  onPlanChanged: (context: MarketInstallContext) => void
  onUnconfirmed: (context: MarketInstallContext) => void
}

const TRANSPORT_THROWS = { throwOnTransportError: true } as const

function resolveExpectedTomlId(plugin: Pick<MarketPlugin, 'slug' | 'github_repo'>): string | null {
  return extractRepoPluginId(plugin.github_repo) || plugin.slug || null
}

export function useMarketInstallFlow(options: UseMarketInstallFlowOptions) {
  const owner = 'handoff'
  const { t } = useI18n()
  const pluginStore = usePluginStore()
  const marketInstalled = useMarketInstalledStore()
  const installTask = useMarketInstallTaskStore()
  const { ensureDownloadPreferences } = useGithubMirrorSource()

  const installTaskDialogVisible = ref(false)
  const installTaskDialogShown = ref(false)
  const marketInstallBusy = ref(false)
  const submitting = ref<MarketInstallContext | null>(null)

  const showInstallResumeBar = computed(() => (
    installTask.running
    && installTask.owner === owner
    && !installTaskDialogVisible.value
    && !!installTask.taskId
  ))

  watch(() => installTask.owner, (ownerNow) => {
    if (ownerNow && ownerNow !== owner) installTaskDialogVisible.value = false
  })

  // The confirmation may still be closing when the task completes. Only a
  // progress dialog that actually opened can send a matching closed event.
  watch(
    () => [installTaskDialogShown.value || installTaskDialogVisible.value, installTask.reservation, installTask.done] as const,
    ([active, reservation, done]) => {
      if (!active && done && reservation !== owner && typeof installTask.dismiss === 'function') {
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
  }

  async function handleCancelInstall(): Promise<void> {
    const result = await installTask.cancel(owner)
    if (result === 'unpaired') ElMessage.warning(t('market.pairRequired'))
    else if (result !== 'ok') ElMessage.warning(t('market.cancelInstallUnavailable'))
  }

  async function resolveApiErrorMessage(payload: unknown, fallbackKey = 'market.installFailed'): Promise<string> {
    const code = readErrorCode(payload)
    return code ? t(await messageKeyReady(resolvePluginInstallErrorKey(code))) : t(fallbackKey)
  }

  function marketInstallContext(
    plugin: MarketPlugin,
    mode: MarketInstallMode,
    installed: InstalledMarketEntry | undefined,
  ): MarketInstallContext {
    return {
      pluginId: String(plugin.id),
      name: plugin.name,
      mode,
      channel: narrowMarketChannel(plugin.latest_channel) === 'beta' ? 'beta' : 'stable',
      fromVersion: installed?.latest_install_source?.version || null,
      toVersion: plugin.version || null,
    }
  }

  async function confirmSpecialUpgradeMode(
    plugin: MarketPlugin,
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

  async function submitMarketInstall(
    plugin: MarketPlugin,
    mode: MarketInstallMode,
    release: ResolvedInstallPayload,
    effectiveSource?: string,
  ): Promise<void> {
    if (marketInstallBusy.value || !installTask.reserve(owner)) {
      ElMessage.warning(t('market.installAlreadyRunning'))
      return
    }
    marketInstallBusy.value = true
    // Bind both fields to the same local record before waiting for preferences.
    const installed = marketInstalled.getInstalledState(plugin)
    const context = marketInstallContext(plugin, mode, installed)
    const replacing = mode === 'upgrade' || mode === 'reinstall'
    const expectedId = (replacing && installed?.plugin_id) || resolveExpectedTomlId(plugin)
    const payload = release
    try {
      if (!payload.package_sha256) {
        ElMessage.error(t('market.installFailed'))
        return
      }
      const bindVersion = replacing && effectiveSource === 'market'
      if (bindVersion && !context.fromVersion) {
        ElMessage.error(t('market.installFailed'))
        return
      }
      try {
        // Bound the whole queue of pending writes as well as each preference request.
        // Initialization can read, seed and save in sequence. Each request has its own 8 s timeout.
        await waitForSharedRequest(ensureDownloadPreferences(), AbortSignal.timeout(30000))
      } catch {
        ElMessage.error(t('mirrorSource.saveFailed'))
        return
      }
      const installRequest: Record<string, unknown> = {
        ...payload,
        canonical_package_url: payload.package_url,
        plugin_id: String(plugin.rawId),
        expected_plugin_toml_id: expectedId,
        ...(bindVersion ? { expected_current_version: context.fromVersion } : {}),
        mode,
        on_conflict: 'fail',
      }
      if (!await confirmSpecialUpgradeMode(plugin, mode, installRequest, effectiveSource)) return
      submitting.value = context
      const res = await fetchBridge('/market/install', {
        method: 'POST',
        signal: AbortSignal.timeout(30000),
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(installRequest),
      }, TRANSPORT_THROWS)
      if (!res || res.status === 403) {
        ElMessage.warning(t('market.pairRequired'))
        return
      }
      if (res.status >= 500) {
        options.onUnconfirmed(context)
        return
      }
      const data = await res.json()
      if (!res.ok) {
        const code = readErrorCode(data)
        if (code === 'plugin_upgrade_plan_changed' || code === 'manual_takeover_plan_changed') {
          ElMessage.warning(t('market.confirmationChanged'))
          options.onPlanChanged(context)
        } else {
          ElMessage.error(await resolveApiErrorMessage(data))
        }
        return
      }
      if (typeof data?.task_id !== 'string' || !/^[\w-]+$/.test(data.task_id)) {
        options.onUnconfirmed(context)
        return
      }
      submitting.value = null
      installTaskDialogVisible.value = true
      const result = await installTask.track(data.task_id, context, owner)
      if (result.ok) {
        const outcome = notifyPluginInstallOutcome(installTask.task?.result ?? {}, t, ElMessage, {
          plugin: context.name,
          successMessage: t(mode === 'install' ? 'market.installSuccess' : 'market.upgradeSuccess', { name: context.name }),
        })
        await pluginStore.syncRegistryAndFetchSummaries({ invalidateInstalled: true }).catch(() => undefined)
        await Promise.allSettled([pluginStore.fetchPluginStatus(undefined, true), marketInstalled.ensureFresh({ force: true, signal: AbortSignal.timeout(8000) })])
        options.onInstalled(outcome.level !== 'success' || outcome.warnings.length > 0)
      } else if (result.unconfirmed) {
        installTaskDialogVisible.value = false
        options.onUnconfirmed(context)
      } else if (result.refused) {
        installTaskDialogVisible.value = false
        ElMessage.warning(t('market.installAlreadyRunning'))
      } else if (!result.canceled && !result.aborted) {
        if (result.errorCode === 'plugin_upgrade_plan_changed' || result.errorCode === 'manual_takeover_plan_changed') {
          options.onPlanChanged(context)
        }
        installTaskDialogVisible.value = true
      }
    } catch {
      // Once submitted, a lost response says nothing about the host's result.
      if (submitting.value) options.onUnconfirmed(context)
      else ElMessage.error(t('market.installFailed'))
    } finally {
      submitting.value = null
      marketInstallBusy.value = false
      installTask.release(owner)
    }
  }

  return {
    submitting,
    installTaskDialogShown,
    installTask,
    installTaskDialogVisible,
    installTaskTitle,
    showInstallResumeBar,
    installResumeText,
    marketInstallBusy,
    submitMarketInstall,
    handleCancelInstall,
    closeInstallTaskDialog,
    onInstallTaskDialogClosed,
  }
}
