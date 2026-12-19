<template>
  <div
    v-if="store.task"
    class="install-progress"
    :class="{ 'install-progress--compact': compact }"
    data-yui-guide-id="market-install-progress"
  >
    <div v-if="props.showVersionTransition && versionLine" class="install-progress__versions">
      {{ versionLine }}
    </div>

    <el-progress
      :percentage="store.percent"
      :status="store.barStatus"
      :stroke-width="props.compact ? 6 : 10"
      :show-text="!props.compact"
    />

    <div v-if="stageText || store.transferText" class="install-progress__meta">
      <span class="install-progress__stage">{{ stageText }}</span>
      <span class="install-progress__transfer">
        <template v-if="props.compact">{{ store.percent }}%</template>
        <template v-if="props.compact && store.transferText"> · </template>
        {{ store.transferText }}
      </span>
    </div>

    <p v-if="downloadSources" class="install-progress__status" data-download-sources>
      {{ downloadSources }}
    </p>

    <p v-if="statusText" class="install-progress__status" :class="statusTone">
      {{ statusText }}
    </p>
    <div v-if="sizeExceeded" class="install-progress__failure" role="note">
      <p v-if="sizeDetails">
        {{ t(sizeDetails.source === 'content_length' ? 'market.packageSizeDeclared' : 'market.packageSizeReceived', sizeDetails) }}
      </p>
      <p>{{ t('market.packageSizeHint') }}</p>
    </div>

    <div class="install-progress__steps-block">
      <button
        class="install-progress__details"
        type="button"
        :aria-expanded="store.detailsExpanded"
        data-yui-guide-id="market-install-details"
        @click="store.toggleDetails()"
      >
        <el-icon class="install-progress__chev" :class="{ 'is-open': store.detailsExpanded }"><ChevDownIcon /></el-icon>
        <span>{{ store.detailsExpanded ? t('market.installDetailsHide') : t('market.installDetails') }}</span>
      </button>

      <ul v-if="store.detailsExpanded" class="install-progress__steps">
        <li
          v-for="step in store.steps"
          :key="step.id"
          class="install-step"
          :class="`install-step--${step.state}`"
          :data-step="step.id"
          :data-state="step.state"
        >
          <span class="install-step__marker" aria-hidden="true">
            <el-icon v-if="step.state === 'done'"><CheckIcon /></el-icon>
            <el-icon v-else-if="step.state === 'failed'"><XCircleIcon /></el-icon>
            <el-icon v-else-if="step.state === 'active'" class="is-spinning"><SpinnerIcon /></el-icon>
            <el-icon v-else-if="step.state === 'stopped'"><MinusIcon /></el-icon>
          </span>
          <span class="install-step__label">{{ t(step.labelKey) }}</span>
          <span v-if="step.id === 'download' && store.transferText" class="install-step__hint">
            {{ store.transferText }}
          </span>
        </li>
      </ul>
      <p v-if="store.detailsExpanded && sizeExceeded && sizeDetails" class="install-progress__diagnostics">
        {{ t('market.packageSizeDiagnostics', sizeDetails) }}
      </p>
    </div>

    <div v-if="props.showCancel && !store.done" class="install-progress__actions">
      <el-button
        text
        size="small"
        :loading="store.cancelling"
        :disabled="store.task?.cancel_requested"
        data-yui-guide-id="market-install-cancel"
        @click="emit('cancel')"
      >
        {{ t('market.cancelInstall') }}
      </el-button>
    </div>

    <el-alert
      v-if="store.overtime && !store.done"
      type="info"
      :closable="false"
      show-icon
      :title="t('market.installTakingLonger')"
    />
    <el-alert
      v-if="store.rollback?.running"
      type="warning"
      :closable="false"
      show-icon
      :title="t('market.rollbackRunning')"
    />
    <el-alert
      v-else-if="store.rollback?.restored === true"
      type="success"
      :closable="false"
      show-icon
      :title="t('market.rollbackCompleted')"
    />
    <el-alert
      v-else-if="rollbackIncomplete"
      type="error"
      :closable="false"
      show-icon
      :title="t('market.rollbackIncomplete')"
    />
    <el-alert
      v-if="store.warnings.length > 0"
      type="warning"
      :closable="false"
      show-icon
      :title="t('package.install.completedWithWarnings', { plugin: store.context?.name || store.context?.pluginId || '', reasons: store.warnings.join('; ') })"
    />
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconCheck, iconChevDown, iconMinus, iconSpinner, iconXCircle } from 'virtual:neko-icons'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import { GITHUB_PROXY_SOURCES } from '@/composables/useGithubMirrorSource'
import { useMarketInstallTaskStore } from '@/stores/marketInstallTask'
import { normalizePluginInstallErrorCode, pluginPackageSizeDetails } from '@/utils/pluginInstallError'
const CheckIcon = nekoElIcon(iconCheck)
const ChevDownIcon = nekoElIcon(iconChevDown)
const MinusIcon = nekoElIcon(iconMinus)
const SpinnerIcon = nekoElIcon(iconSpinner)
const XCircleIcon = nekoElIcon(iconXCircle)

interface Props {
  /** Tighter layout for the update float window: no bar label, thin bar. */
  compact?: boolean
  /** Render a cancel control. The Market dialog keeps its own in the footer. */
  showCancel?: boolean
  /** The float window already lists `current → latest` on the row itself. */
  showVersionTransition?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  compact: false,
  showVersionTransition: true,
  showCancel: false,
})

const emit = defineEmits<{ cancel: [] }>()

const { t } = useI18n()
const store = useMarketInstallTaskStore()

function downloadSourceLabel(sourceId: string): string {
  if (sourceId === 'github-direct') return t('mirrorSource.direct')
  return GITHUB_PROXY_SOURCES.find((source) => source.id === sourceId)?.label ?? sourceId
}

/** The routes the backend is actually using, which may differ from the saved preference. */
const downloadSources = computed(() => {
  const task = store.task
  if (task?.stage !== 'download' || !task.active_sources?.length) return ''
  return t('mirrorSource.actualSources', {
    sources: task.active_sources.map(downloadSourceLabel).join(', '),
  })
})

const sizeExceeded = computed(() => store.task?.status === 'failed'
  && normalizePluginInstallErrorCode(store.task.error_code) === 'package_size_exceeded')
const sizeDetails = computed(() => pluginPackageSizeDetails(store.task?.error_details))

const versionLine = computed(() => {
  const ctx = store.context
  if (!ctx) return ''
  const versions = [ctx.fromVersion, ctx.toVersion].filter(Boolean).join(' → ')
  const channel = ctx.channel ? t(`plugins.installSource.channelLabels.${ctx.channel}`) : ''
  return [versions, channel].filter(Boolean).join(' · ')
})

const stageText = computed(() => (
  store.done ? '' : t(store.stageLabelKey)
))

/** Terminal copy only — the running state is already carried by the stage line. */
const statusText = computed(() => {
  const status = store.task?.status
  if (status === 'completed') {
    // Same rule as the Market dialog title: every replacement mode
    // (upgrade / reinstall / override_builtin) reads as an upgrade.
    const mode = store.context?.mode
    return t(mode && mode !== 'install' ? 'market.installCompletedUpgrade' : 'market.installCompleted')
  }
  if (status === 'canceled') return t('market.installCancelled')
  if (status === 'failed') return t(store.errorKey || 'market.installFailed')
  return ''
})

const statusTone = computed(() => (
  store.task?.status === 'failed' ? 'install-progress__status--error' : ''
))

// Driven by the backend's rollback verdict, as the Market dialog did before:
// `prepared` is set before the transaction even revalidates (a changed plan
// fails without touching anything), and an override source-switch failure
// reports its damage through `rollback_code` without ever setting `prepared`.
const rollbackIncomplete = computed(() => {
  const code = store.rollback?.rollback_code || store.task?.error_code || ''
  return code === 'override_rollback_incomplete' || code === 'upgrade_rollback_incomplete'
})
</script>

<style scoped>
.install-progress {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.install-progress__failure p {
  margin: 0 0 6px;
  overflow-wrap: anywhere;
}

.install-progress__diagnostics {
  color: var(--nk-ink-2);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  overflow-wrap: anywhere;
}

.install-progress--compact {
  gap: 6px;
}

.install-progress__versions {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-sm);
  letter-spacing: 0;
  color: var(--nk-ink-2);
  font-variant-numeric: tabular-nums;
}

.install-progress__meta {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--nk-s-3);
  font-size: var(--nk-fs-xs);
  color: var(--nk-ink-2);
  font-variant-numeric: tabular-nums;
}

.install-progress__transfer {
  font-family: var(--nk-font-num);
  text-align: right;
}

.install-progress__status {
  margin: 0;
  font-size: var(--nk-fs-sm);
  line-height: 1.5;
  color: var(--nk-ink);
}

.install-progress__status--error {
  color: var(--nk-danger);
}

.install-progress__actions {
  display: flex;
  justify-content: flex-end;
}

.install-progress__steps-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.install-progress__details {
  align-self: flex-start;
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-1);
  padding: 2px 8px;
  margin-left: -8px;
  border: none;
  border-radius: var(--nk-r-row);
  background: transparent;
  color: var(--nk-primary-ink);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  cursor: pointer;
  transition: background-color var(--nk-t-fast) var(--nk-ease);
}

.install-progress__details:hover {
  background: var(--nk-primary-soft);
}

.install-progress__steps {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-1);
}

.install-step {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  font-size: var(--nk-fs-xs);
  line-height: 1.5;
  color: var(--nk-ink-2);
}

.install-step__marker {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 14px;
  height: 14px;
  font-size: var(--nk-fs-xs);
}

.install-step--done {
  color: var(--nk-ink);
}

.install-step--done .install-step__marker {
  color: var(--nk-ok);
}

.install-step--active {
  color: var(--nk-primary-ink);
  font-weight: 500;
}

.install-step--failed {
  color: var(--nk-danger);
  font-weight: 500;
}

.install-step--stopped {
  color: var(--nk-warn);
  font-weight: 500;
}

.install-step__label {
  flex: 1 1 auto;
  min-width: 0;
}

.install-step__hint {
  flex: none;
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  color: var(--nk-ink-2);
}

/* one chev-down for both: turned over while the details are open */
.install-progress__chev {
  transition: transform var(--nk-t-fast) var(--nk-ease);
}

.install-progress__chev.is-open {
  transform: rotate(180deg);
}

.is-spinning {
  animation: install-progress-spin 0.8s linear infinite;
}

@keyframes install-progress-spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}

@media (prefers-reduced-motion: reduce) {
  .is-spinning {
    animation: none;
  }

  .install-progress__chev {
    transition: none;
  }

  .install-progress__details {
    transition: none;
  }
}
</style>
