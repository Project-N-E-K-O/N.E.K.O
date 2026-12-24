<template>
  <el-dialog
    v-model="handoffDialogVisible"
    @closed="handleHandoffClosed"
    :title="handoffDialogTitle"
    width="min(440px, calc(100vw - 32px))"
    append-to-body
    align-center
    :close-on-click-modal="!handoffLoading"
  >
    <div v-if="handoffLoading" class="market-handoff-dialog__loading">
      <el-icon class="is-loading"><Loading /></el-icon>
      <span>{{ w('market.handoff.loading') }}</span>
    </div>
    <div v-else class="market-handoff-dialog__body">
      <template v-if="handoffTargetPlugin">
        <div class="market-handoff-dialog__header">
          <img
            v-if="handoffTargetPlugin.icon_url && !handoffIconFailed"
            :src="handoffTargetPlugin.icon_url"
            @error="handoffIconFailed = true"
            alt=""
            class="market-handoff-dialog__icon"
          />
          <div v-else class="market-handoff-dialog__monogram" aria-hidden="true">
            {{ handoffMonogram }}
          </div>
          <div class="market-handoff-dialog__meta">
            <div class="market-handoff-dialog__name">{{ handoffTargetPlugin.name }}</div>
            <div class="market-handoff-dialog__author">
              {{ handoffTargetPlugin.author?.name || t('market.unknownAuthor') }}
            </div>
          </div>
        </div>
        <p
          v-if="handoffTargetPlugin.short_description || handoffTargetPlugin.description"
          class="market-handoff-dialog__desc"
        >
          {{ handoffTargetPlugin.short_description || handoffTargetPlugin.description }}
        </p>
        <div v-if="handoffRelease" class="market-handoff-dialog__versions">
          <el-tag size="small" type="primary">
            {{ w('market.handoff.versionLabel') }}: v{{ handoffRelease.version }}
          </el-tag>
          <el-tag size="small" type="info">
            {{ t('plugins.installSource.channel.market') }} · {{ t(`plugins.installSource.channelLabels.${handoffChannel}`) }}
          </el-tag>
          <el-tag v-if="handoffAction?.currentVersion" size="small" type="info">
            {{ w('market.handoff.installedVersionLabel') }}: v{{ handoffAction.currentVersion }}
          </el-tag>
        </div>
        <el-alert
          v-if="anotherInstallRunning"
          type="warning"
          :closable="false"
          show-icon
          :title="w('market.handoff.installBusyHint')"
        />
        <el-alert
          v-else-if="handoffNotice"
          :type="handoffNotice.type"
          :closable="false"
          show-icon
          :title="handoffNotice.message"
        />
      </template>
      <el-alert
        v-if="handoffError"
        type="error"
        :closable="false"
        show-icon
        :title="handoffError"
      />
    </div>
    <template #footer>
      <el-button @click="handoffDialogVisible = false">
        {{ handoffDismissLabel }}
      </el-button>
      <el-button
        v-if="retryRequest"
        type="primary"
        @click="openHandoffConfirm(retryRequest)"
      >
        {{ t('market.retry') }}
      </el-button>
      <el-button
        v-else-if="handoffConfirmLabel && handoffInstallMode"
        type="primary"
        :disabled="handoffLoading || !!handoffError || marketInstallBusy || anotherInstallRunning"
        @click="confirmHandoffInstall"
      >
        {{ handoffConfirmLabel }}
      </el-button>
    </template>
  </el-dialog>

  <el-dialog
    :model-value="installTaskDialogVisible && !handoffClosing"
    @update:model-value="installTaskDialogVisible = $event"
    :title="installTaskTitle"
    width="min(420px, calc(100vw - 32px))"
    append-to-body
    align-center
    :lock-scroll="true"
    :close-on-click-modal="false"
    :show-close="installTask.done"
    @open="installTaskDialogShown = true"
    @closed="onInstallTaskDialogClosed"
  >
    <MarketInstallProgress />
    <template #footer>
      <el-button
        v-if="!installTask.done"
        :loading="installTask.cancelling"
        :disabled="installTask.task?.cancel_requested"
        @click="handleCancelInstall"
      >
        {{ t('market.cancelInstall') }}
      </el-button>
      <el-button
        v-if="!installTask.done"
        @click="closeInstallTaskDialog"
      >
        {{ t('market.silentInstall') }}
      </el-button>
      <el-button
        v-if="installTask.done"
        type="primary"
        @click="closeInstallTaskDialog"
      >
        {{ t('common.close') }}
      </el-button>
    </template>
  </el-dialog>

  <Teleport to="body">
    <div v-if="submitting" class="market-handoff-resume" role="status" aria-live="polite">
      <el-icon class="is-loading" aria-hidden="true"><Loading /></el-icon>
      <span class="market-handoff-resume__text">
        {{ submitting.name }} v{{ submitting.toVersion }} · {{ t('market.installStage.pending') }}
      </span>
    </div>
    <div
      v-else-if="showInstallResumeBar"
      class="market-handoff-resume"
      role="status"
      aria-live="polite"
    >
      <el-icon class="is-loading" aria-hidden="true"><Loading /></el-icon>
      <span class="market-handoff-resume__text" :title="installResumeText">
        {{ installResumeText }}
      </span>
      <span class="market-handoff-resume__percent">{{ installTask.percent }}%</span>
      <el-button
        size="small"
        text
        type="primary"
        @click="installTaskDialogVisible = true"
      >
        {{ t('market.viewInstallProgress') }}
      </el-button>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import { usePluginConsoleWords } from './console/words'
import { Loading } from '@element-plus/icons-vue'
import MarketInstallProgress from '@/components/plugin/MarketInstallProgress.vue'
import {
  fetchMarketPluginDetailed,
  fetchMarketPluginVersions,
  isMarketAvailable,
  type MarketPlugin,
} from '@/api/market'
import { useMarketInstallFlow } from '@/composables/useMarketInstallFlow'
import type { MarketInstallMode } from '@/stores/marketInstallTask'
import { useMarketInstalledStore } from '@/stores/marketInstalled'
import { usePluginStore } from '@/stores/plugin'
import { useUserPreferenceStore } from '@/stores/userPreference'
import {
  resolveHandoffRelease,
  withHandoffRelease,
  type MarketHandoffRequest,
  type ResolvedInstallPayload,
} from '@/utils/marketHandoff'
import { localPluginIdentityKeys, marketLocalIdentityKeys } from '@/utils/marketPluginIdentity'
import {
  deriveMarketPluginAction,
  inferUnresolvedLocalConflict,
  normalizeEffectiveSource,
  type MarketPluginAction,
} from '@/utils/marketPluginInstallState'
import { compareVersion } from '@/utils/version'

interface Props {
  handoff?: MarketHandoffRequest | null
  autoCloseOnSuccess?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  handoff: null,
  autoCloseOnSuccess: true,
})

const emit = defineEmits<{
  finished: [nonce: number]
}>()

const { t } = useI18n()
const { w } = usePluginConsoleWords()
const pluginStore = usePluginStore()
const marketInstalled = useMarketInstalledStore()
const userPref = useUserPreferenceStore()

const localPluginKeys = computed(() => localPluginIdentityKeys(pluginStore.pluginSummariesWithStatus))

function getMarketAction(plugin: MarketPlugin): MarketPluginAction {
  const state = marketInstalled.getInstalledState(plugin)
  const unresolvedLocalConflict = inferUnresolvedLocalConflict(
    marketInstalled.loaded,
    state,
    marketLocalIdentityKeys(plugin).some((key) => localPluginKeys.value.has(key)),
  )
  // Bind both the displayed comparison and the install request to the recorded release.
  const recorded = state?.latest_install_source?.version
  const market = normalizeEffectiveSource(state) === 'market'
  return deriveMarketPluginAction(
    market && recorded ? { ...state, effective_version: recorded } : state,
    plugin.version,
    plugin.has_release,
    unresolvedLocalConflict,
  )
}

let autoCloseTimer: ReturnType<typeof setTimeout> | null = null
// Only a renewed confirmation carries the previously displayed release channel.
type HandoffLookup = { pluginId: string; version: string; confirmedChannel?: 'stable' | 'beta' }
let changedPlan: HandoffLookup | null = null

function clearAutoCloseTimer(): void {
  if (autoCloseTimer !== null) {
    clearTimeout(autoCloseTimer)
    autoCloseTimer = null
  }
}

const {
  installTask,
  installTaskDialogVisible,
  installTaskTitle,
  showInstallResumeBar,
  installResumeText,
  marketInstallBusy,
  submitting,
  installTaskDialogShown,
  submitMarketInstall,
  handleCancelInstall,
  closeInstallTaskDialog,
  onInstallTaskDialogClosed,
} = useMarketInstallFlow({
  onUnconfirmed: ({ name }) => {
    ElMessage.warning(w('market.handoff.resultUnknown', { name }))
  },
  onPlanChanged: (context) => {
    changedPlan = {
      pluginId: context.pluginId.replace(/^market-/, ''),
      version: context.toVersion || '',
      confirmedChannel: context.channel ?? 'stable',
    }
  },
  onInstalled: (hadWarnings) => {
    if (props.autoCloseOnSuccess && !hadWarnings && !installTask.detailsExpanded) {
      clearAutoCloseTimer()
      autoCloseTimer = setTimeout(() => {
        autoCloseTimer = null
        installTaskDialogVisible.value = false
      }, 650)
    }
  },
})

watch(
  () => installTask.detailsExpanded,
  (expanded) => {
    if (expanded) clearAutoCloseTimer()
  },
)

const handoffDialogVisible = ref(false)
const handoffChannel = computed(() => {
  const channel = handoffRelease.value?.channel
  return channel === 'stable' || channel === 'beta' ? channel : 'unknown'
})
// Keep polling during the leave animation, but expose just one modal to the user.
const handoffClosing = ref(false)
watch(handoffDialogVisible, (visible) => { handoffClosing.value = !visible }, { flush: 'sync' })
function handleHandoffClosed(): void {
  // Escape and the title-bar close button emit closed before the v-model update.
  handoffDialogVisible.value = false
  handoffClosing.value = false
}
const handoffLoading = ref(false)
const handoffError = ref('')
const retryRequest = ref<HandoffLookup | null>(null)
const handoffTargetPlugin = ref<MarketPlugin | null>(null)
const handoffIconFailed = ref(false)
const handoffRelease = ref<ResolvedInstallPayload | null>(null)
const handoffAction = ref<MarketPluginAction | null>(null)
let handoffRequestSeq = 0

const anotherInstallRunning = computed(() => (
  installTask.running || Boolean(installTask.reservation)
))

const handoffMonogram = computed(() => {
  const name = handoffTargetPlugin.value?.name?.trim() || ''
  return Array.from(name)[0]?.toUpperCase() || 'N'
})

const isDowngrade = computed(() => {
  const current = handoffAction.value?.currentVersion
  const target = handoffRelease.value?.version
  if (!current || !target) return false
  return compareVersion(current, target) > 0
})

const handoffInstallMode = computed<MarketInstallMode | null>(() => {
  const action = handoffAction.value
  if (!action) return null
  if (action.kind === 'install' || action.kind === 'override_builtin') return action.kind
  if (action.effectiveSource === 'manual') return 'upgrade'
  if (action.kind === 'upgrade' || action.kind === 'installed') {
    return isDowngrade.value ? 'reinstall' : action.kind === 'upgrade' ? 'upgrade' : 'reinstall'
  }
  return null
})

const handoffConfirmLabel = computed(() => {
  const action = handoffAction.value
  const mode = handoffInstallMode.value
  if (!action || !mode) return ''
  if (mode === 'install') return w('market.handoff.confirmInstall')
  if (mode === 'override_builtin') return w('market.handoff.confirmUpgrade')
  if (isDowngrade.value) return w('market.handoff.confirmDowngrade')
  if (action.effectiveSource === 'manual') return w('market.handoff.confirmReplace')
  if (mode === 'upgrade') return w('market.handoff.confirmUpgrade')
  return w('market.handoff.confirmReinstall')
})

const handoffNotice = computed<{ type: 'info' | 'warning'; message: string } | null>(() => {
  const action = handoffAction.value
  if (!action) return null
  if (action.kind === 'builtin') {
    return { type: 'warning', message: t('market.usingBuiltin') }
  }
  if (action.kind === 'blocked') {
    const message = action.effectiveSource === 'imported'
      ? w('market.handoff.importedBlockedHint')
      : t('market.autoUpgradeBlocked')
    return { type: 'warning', message }
  }
  const target = handoffRelease.value?.version
  const current = action.currentVersion
  if (!target) return null
  if (action.effectiveSource === 'manual' && current) {
    return {
      type: 'warning',
      message: w(isDowngrade.value ? 'market.handoff.manualDowngradeHint' : 'market.handoff.manualReplaceHint', {
        current,
        version: target,
      }),
    }
  }
  if (isDowngrade.value && current) {
    return {
      type: 'warning',
      message: w('market.handoff.downgradeHint', { current, version: target }),
    }
  }
  if ((action.kind === 'upgrade' || action.kind === 'override_builtin') && current) {
    return {
      type: 'info',
      message: w('market.handoff.upgradeHint', { current, version: target }),
    }
  }
  if (action.kind === 'installed') {
    return {
      type: 'info',
      message: w('market.handoff.alreadyInstalledSameVersion', { version: target }),
    }
  }
  return null
})

const handoffDialogTitle = computed(() => (
  !handoffLoading.value && !handoffInstallMode.value
    ? w('market.handoff.unavailableTitle')
    : w('market.handoff.title')
))

const handoffDismissLabel = computed(() => (
  !handoffLoading.value && !handoffInstallMode.value
    ? t('common.close')
    : w('market.handoff.cancel')
))

async function openHandoffConfirm(request: HandoffLookup): Promise<void> {
  const seq = ++handoffRequestSeq
  handoffDialogVisible.value = true
  handoffLoading.value = true
  retryRequest.value = null
  handoffError.value = ''
  handoffTargetPlugin.value = null
  handoffIconFailed.value = false
  handoffRelease.value = null
  handoffAction.value = null

  try {
    const available = await isMarketAvailable()
    if (!available) {
      if (seq === handoffRequestSeq) handoffError.value = t('market.notConfigured')
      return
    }

    const preferredChannel = request.confirmedChannel ??
      (!request.version && userPref.channel === 'beta' ? 'beta' : 'stable')
    const revision = pluginStore.registryRevision
    const [pluginResult, preferredVersions, initialSnapshot] = await Promise.all([
      fetchMarketPluginDetailed(request.pluginId),
      fetchMarketPluginVersions(request.pluginId, { channel: preferredChannel, version: request.version }),
      marketInstalled.ensureFresh({ force: true, signal: AbortSignal.timeout(8000) }),
      pluginStore.pluginSummariesWithStatus.length === 0
        ? pluginStore.fetchPluginSummaries().catch(() => undefined)
        : Promise.resolve(),
    ])
    if (seq !== handoffRequestSeq || !handoffDialogVisible.value) return
    if (!pluginResult.plugin) {
      if (!pluginResult.notFound) retryRequest.value = request
      handoffError.value = w(
        pluginResult.notFound ? 'market.handoff.pluginNotFound' : 'market.handoff.loadFailed',
      )
      return
    }
    const plugin = pluginResult.plugin
    handoffTargetPlugin.value = plugin
    // Opening Installed can finish its initial registry sync during the first
    // lookup. Rejoin the current revision once, without retrying genuine outages.
    const installed = revision === pluginStore.registryRevision
      ? initialSnapshot
      : await marketInstalled.ensureFresh({ signal: AbortSignal.timeout(8000) })
    if (seq !== handoffRequestSeq || !handoffDialogVisible.value) return
    if (!installed || !Array.isArray(preferredVersions)) {
      retryRequest.value = request
      handoffError.value = w(!installed ? 'market.handoff.installedLookupFailed' : 'market.handoff.versionLookupFailed',
        { version: request.version || plugin.version })
      return
    }

    let versionsForLookup: Awaited<ReturnType<typeof fetchMarketPluginVersions>> = preferredVersions
    let matched = resolveHandoffRelease(plugin, versionsForLookup, request.version, preferredChannel)
    if (!matched && !request.version && preferredChannel !== 'stable') {
      versionsForLookup = await fetchMarketPluginVersions(request.pluginId, { channel: 'stable', version: request.version })
      if (seq !== handoffRequestSeq || !handoffDialogVisible.value) return
      if (!Array.isArray(versionsForLookup)) {
        retryRequest.value = request
        handoffError.value = w('market.handoff.versionLookupFailed', { version: request.version || plugin.version })
        return
      }
      matched = resolveHandoffRelease(plugin, versionsForLookup, request.version)
    }
    if (!matched) {
      handoffTargetPlugin.value = plugin
      handoffError.value = w('market.handoff.versionUnavailable', {
        version: request.version || plugin.version || 'latest',
      })
      return
    }

    const resolvedPlugin = withHandoffRelease(plugin, matched)
    handoffTargetPlugin.value = resolvedPlugin
    handoffRelease.value = matched
    const action = getMarketAction(resolvedPlugin)
    if (action.effectiveSource === 'market' && !marketInstalled.getInstalledState(plugin)?.latest_install_source?.version) {
      handoffError.value = w('market.handoff.installedLookupFailed')
      retryRequest.value = request
      return
    }
    handoffAction.value = action
  } catch {
    if (seq === handoffRequestSeq) {
      retryRequest.value = request
      handoffError.value = w('market.handoff.loadFailed')
    }
  } finally {
    if (seq === handoffRequestSeq) handoffLoading.value = false
  }
}

async function confirmHandoffInstall(): Promise<void> {
  const plugin = handoffTargetPlugin.value
  const release = handoffRelease.value
  const mode = handoffInstallMode.value
  const effectiveSource = handoffAction.value?.effectiveSource
  if (!plugin || !release || !mode || anotherInstallRunning.value) return
  const current = getMarketAction(plugin)
  const shown = handoffAction.value
  if (marketInstalled.stale || !shown || current.kind !== shown.kind ||
      current.currentVersion !== shown.currentVersion || current.effectiveSource !== shown.effectiveSource) {
    await openHandoffConfirm({
      pluginId: String(plugin.rawId), version: release.version,
      confirmedChannel: release.channel === 'beta' ? 'beta' : 'stable',
    })
    return
  }
  clearAutoCloseTimer()
  handoffDialogVisible.value = false
  await submitMarketInstall(plugin, mode, release, effectiveSource)
}

// Keep the queue head until the user closes the confirmation or its progress dialog.
const occupied = computed(() => Boolean(
  handoffDialogVisible.value || handoffClosing.value || marketInstallBusy.value ||
  installTaskDialogShown.value || installTaskDialogVisible.value,
))
let activeNonce: number | undefined

function receiveHandoff(request: MarketHandoffRequest | null) {
  if (!request?.pluginId) return
  if (occupied.value) {
    if (activeNonce === request.nonce && showInstallResumeBar.value) installTaskDialogVisible.value = true
    return
  }
  activeNonce = request.nonce
  void openHandoffConfirm({ pluginId: request.pluginId, version: request.version })
}

watch(() => props.handoff, receiveHandoff, { immediate: true })
watch(occupied, (busy) => {
  if (busy) return
  // Re-read the original target before handing the slot to the next link.
  // A changed plan always needs a new user decision, never another POST.
  if (changedPlan) {
    const request = changedPlan
    changedPlan = null
    void openHandoffConfirm(request)
    return
  }
  if (!props.handoff) return
  if (activeNonce === props.handoff.nonce) emit('finished', activeNonce)
  else receiveHandoff(props.handoff)
}, { flush: 'post' })

onBeforeUnmount(() => {
  handoffRequestSeq++
  clearAutoCloseTimer()
})
</script>

<style scoped>
.market-handoff-dialog__loading {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px 0;
  color: var(--el-text-color-secondary);
}

.market-handoff-dialog__body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.market-handoff-dialog__header {
  display: flex;
  align-items: center;
  gap: 12px;
}

.market-handoff-dialog__icon {
  width: 44px;
  height: 44px;
  border-radius: 10px;
  object-fit: cover;
  flex: none;
}

.market-handoff-dialog__monogram {
  width: 44px;
  height: 44px;
  border-radius: 10px;
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 18px;
  font-weight: 700;
  color: var(--el-color-primary);
  background: color-mix(in srgb, var(--el-color-primary) 12%, transparent);
  border: 1px solid color-mix(in srgb, var(--el-color-primary) 24%, transparent);
}

.market-handoff-dialog__meta {
  min-width: 0;
}

.market-handoff-dialog__name {
  font-size: 15px;
  font-weight: 600;
  color: var(--el-text-color-primary);
}

.market-handoff-dialog__author {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.market-handoff-dialog__desc {
  margin: 0;
  font-size: 13px;
  line-height: 1.5;
  color: var(--el-text-color-regular);
}

.market-handoff-dialog__versions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.market-handoff-resume {
  position: fixed;
  right: 20px;
  bottom: 20px;
  z-index: 2000;
  display: flex;
  align-items: center;
  gap: 8px;
  max-width: min(360px, calc(100vw - 40px));
  padding: 8px 12px;
  border: 1px solid var(--el-color-primary-light-7);
  border-radius: var(--radius-chip);
  background: var(--surface-card, var(--el-bg-color));
  box-shadow: var(--surface-shadow);
  font-size: 12px;
  color: var(--el-text-color-regular);
}

.market-handoff-resume__text {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.market-handoff-resume__percent {
  flex: none;
  color: var(--el-text-color-secondary);
  font-variant-numeric: tabular-nums;
}
</style>
