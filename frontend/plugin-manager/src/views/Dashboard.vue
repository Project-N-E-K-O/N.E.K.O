<template>
  <div class="dashboard">
    <div class="dashboard-hero nk-card" data-yui-guide-id="plugin-dashboard-hero">
      <div>
        <h1 class="dashboard-hero__title">
          <span class="nk-capbox">{{ $t('dashboard.title') }}</span>
        </h1>
        <p class="dashboard-hero__subtitle">{{ $t('dashboard.tutorialHint') }}</p>
      </div>
      <el-button
        type="primary"
        class="dashboard-hero__guide"
        data-yui-guide-id="plugin-dashboard-guide-button"
        @click="handleStartTutorial"
      >
        {{ $t('dashboard.startTutorial') }}
      </el-button>
    </div>

    <!-- ── Stats row ── -->
    <div
      class="stats-row"
      data-yui-guide-id="plugin-dashboard-stats"
    >
      <div
        v-for="(stat, index) in statCards"
        v-motion="{ preset: 'card', index }"
        :key="stat.key"
        class="stat-card"
        :class="`stat-card--${stat.key}`"
      >
        <div class="stat-card__icon">
          <el-icon :size="24"><component :is="stat.icon" /></el-icon>
        </div>
        <div class="stat-card__body">
          <span class="stat-card__value">{{ stat.value }}</span>
          <span class="stat-card__label">{{ stat.label }}</span>
        </div>
      </div>
    </div>

    <!-- ── Main grid ── -->
    <div class="main-grid">
      <!-- Global metrics -->
      <div
        v-motion="{ preset: 'section', index: 4 }"
        class="panel panel--metrics"
        data-yui-guide-id="plugin-dashboard-metrics"
      >
        <div class="panel__header">
          <span class="panel__title">{{ $t('dashboard.globalMetrics') }}</span>
          <button
            type="button"
            class="panel__action"
            :aria-label="$t('common.refresh')"
            :title="$t('common.refresh')"
            :disabled="metricsLoading"
            @click="handleRefreshMetrics"
          >
            <el-icon :class="{ 'spin': metricsLoading }"><Refresh /></el-icon>
          </button>
        </div>

        <div v-if="globalMetrics" class="metrics-grid">
          <div class="gauge-card">
            <div class="gauge">
              <svg viewBox="0 0 80 80" class="gauge__svg">
                <circle cx="40" cy="40" r="34" class="gauge__track" />
                <circle
                  cx="40" cy="40" r="34"
                  class="gauge__fill gauge__fill--cpu"
                  :style="{ strokeDashoffset: cpuOffset }"
                />
              </svg>
              <span class="gauge__value">{{ cpuDisplay }}</span>
            </div>
            <span class="gauge-card__label">{{ $t('dashboard.totalCpuUsage') }}</span>
          </div>

          <div class="gauge-card">
            <div class="gauge">
              <svg viewBox="0 0 80 80" class="gauge__svg">
                <circle cx="40" cy="40" r="34" class="gauge__track" />
                <circle
                  cx="40" cy="40" r="34"
                  class="gauge__fill gauge__fill--mem"
                  :style="{ strokeDashoffset: memOffset }"
                />
              </svg>
              <span class="gauge__value">{{ memDisplay }}</span>
            </div>
            <span class="gauge-card__label">{{ $t('dashboard.totalMemoryUsage') }}</span>
          </div>

          <div class="metric-mini">
            <el-icon :size="20" class="metric-mini__icon"><Connection /></el-icon>
            <span class="metric-mini__value">{{ globalMetrics.total_threads }}</span>
            <span class="metric-mini__label">{{ $t('dashboard.totalThreads') }}</span>
          </div>

          <div class="metric-mini">
            <el-icon :size="20" class="metric-mini__icon"><Lightning /></el-icon>
            <span class="metric-mini__value">{{ globalMetrics.active_plugins }}</span>
            <span class="metric-mini__label">{{ $t('dashboard.activePlugins') }}</span>
          </div>
        </div>

        <div v-else class="panel__empty">
          <span>{{ $t('dashboard.noMetricsData') }}</span>
        </div>
      </div>

      <!-- Server info -->
      <div
        v-motion="{ preset: 'section', index: 5 }"
        class="panel panel--server"
        data-yui-guide-id="plugin-dashboard-server"
      >
        <div class="panel__header">
          <span class="panel__title">{{ $t('dashboard.serverInfo') }}</span>
        </div>

        <div v-if="serverInfoLoading" class="panel__loading">
          <el-icon class="spin"><Refresh /></el-icon>
          <span>{{ $t('common.loading') }}</span>
        </div>

        <div v-else-if="serverInfoError" class="panel__error">
          {{ $t('dashboard.failedToLoadServerInfo') }}
        </div>

        <div v-else-if="serverInfo" class="server-info">
          <div class="server-info__item">
            <span class="server-info__label">{{ $t('dashboard.sdkVersion') }}</span>
            <span class="server-info__badge">{{ serverInfo.sdk_version }}</span>
          </div>
          <div class="server-info__item">
            <span class="server-info__label">{{ $t('dashboard.totalPlugins') }}</span>
            <span class="server-info__value">{{ totalPlugins }}</span>
          </div>
          <div class="server-info__item">
            <span class="server-info__label">{{ $t('dashboard.updateTime') }}</span>
            <span class="server-info__value">{{ serverInfo.time ? formatTime(serverInfo.time) : '—' }}</span>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { vMotion } from '@/motion/directive'
import { useI18n } from 'vue-i18n'
import { usePluginStore } from '@/stores/plugin'
import { useMetricsStore } from '@/stores/metrics'
import { getServerInfo } from '@/api/plugins'
import { startPluginDashboardTutorial } from '@/tutorialBootstrap'
import type { PluginDashboardLocalTutorialStep } from '@/yui-guide-runtime'
import { ElMessage } from 'element-plus'
import { PluginStatus, METRICS_REFRESH_INTERVAL } from '@/utils/constants'
import type { ServerInfo, GlobalMetrics } from '@/types/api'
import { Box, VideoPlay, CloseBold, WarningFilled, Connection, Lightning, Refresh } from '@element-plus/icons-vue'
import dayjs from 'dayjs'

const { t } = useI18n()
const pluginStore = usePluginStore()
const metricsStore = useMetricsStore()

const serverInfo = ref<ServerInfo | null>(null)
const serverInfoLoading = ref(false)
const serverInfoError = ref(false)
const metricsLoading = ref(false)
const globalMetrics = ref<GlobalMetrics | null>(null)
let metricsTimer: number | null = null
let dashboardDisposed = false
const GOODBYE_RESOURCE_SUSPEND_STORAGE_KEY = 'neko-goodbye-resource-suspended'

function isGoodbyeResourceSuspendingOrSuspended() {
  if (typeof window === 'undefined') return false
  try {
    const helper = (window as any).isNekoGoodbyeResourceSuspendingOrSuspended
    if (typeof helper === 'function' && helper()) return true
    if ((window as any).goodbyeResourceSuspended === true) return true
    if ((window as any).__nekoGoodbyeResourceSuspendPending === true) return true
    return window.localStorage.getItem(GOODBYE_RESOURCE_SUSPEND_STORAGE_KEY) === 'true'
  } catch {
    return false
  }
}

// ── Computed stats ────────────────────────────────────────────────────

const totalPlugins = computed(() => pluginStore.pluginSummaries.length)
const statusCounts = computed(() => {
  const counts = { running: 0, stopped: 0, crashed: 0 }
  for (const plugin of pluginStore.pluginSummariesWithStatus) {
    if (plugin.status === PluginStatus.RUNNING) counts.running += 1
    else if (plugin.status === PluginStatus.STOPPED) counts.stopped += 1
    else if (plugin.status === PluginStatus.CRASHED) counts.crashed += 1
  }
  return counts
})
const runningCount = computed(() => statusCounts.value.running)
const stoppedCount = computed(() => statusCounts.value.stopped)
const crashedCount = computed(() => statusCounts.value.crashed)

const statCards = computed(() => [
  { key: 'total', icon: Box, value: totalPlugins.value, label: t('dashboard.totalPlugins') },
  { key: 'running', icon: VideoPlay, value: runningCount.value, label: t('dashboard.running') },
  { key: 'stopped', icon: CloseBold, value: stoppedCount.value, label: t('dashboard.stopped') },
  { key: 'crashed', icon: WarningFilled, value: crashedCount.value, label: t('dashboard.crashed') },
])

// ── Gauge math ────────────────────────────────────────────────────────

const CIRCUMFERENCE = 2 * Math.PI * 34 // r=34

const cpuPercent = computed(() => Math.min(globalMetrics.value?.total_cpu_percent ?? 0, 100))
const memPercent = computed(() => Math.min(globalMetrics.value?.total_memory_percent ?? 0, 100))

const cpuOffset = computed(() => CIRCUMFERENCE - (cpuPercent.value / 100) * CIRCUMFERENCE)
const memOffset = computed(() => CIRCUMFERENCE - (memPercent.value / 100) * CIRCUMFERENCE)

const cpuDisplay = computed(() => cpuPercent.value.toFixed(1) + '%')
const memDisplay = computed(() => {
  const mb = globalMetrics.value?.total_memory_mb ?? 0
  if (mb >= 1024) return (mb / 1024).toFixed(1) + 'G'
  return mb.toFixed(0) + 'M'
})

// ── Helpers ───────────────────────────────────────────────────────────

function formatTime(time: string): string {
  return dayjs(time).format('YYYY-MM-DD HH:mm:ss')
}

// ── Data fetching ─────────────────────────────────────────────────────

async function fetchServerInfo() {
  serverInfoLoading.value = true
  serverInfoError.value = false
  try {
    const info = await getServerInfo()
    if (info && typeof info === 'object') {
      serverInfo.value = {
        sdk_version: info.sdk_version || 'Unknown',
        plugins_count: info.plugins_count ?? 0,
        time: info.time || new Date().toISOString(),
      }
    } else {
      throw new Error('Invalid response')
    }
  } catch {
    serverInfoError.value = true
  } finally {
    serverInfoLoading.value = false
  }
}

async function fetchGlobalMetrics() {
  metricsLoading.value = true
  try {
    const response = await metricsStore.fetchAllMetrics()
    if (response?.global) {
      globalMetrics.value = response.global
    }
  } catch {
    // silent
  } finally {
    metricsLoading.value = false
  }
}

async function handleRefreshMetrics() {
  await fetchGlobalMetrics()
}

function handleStartTutorial() {
  const steps: PluginDashboardLocalTutorialStep[] = [
    {
      targetId: 'plugin-dashboard-guide-button',
      title: t('yuiTutorial.steps.start.title'),
      body: t('yuiTutorial.steps.start.body'),
      motion: 'click',
      durationMs: 1800,
    },
    {
      targetId: 'plugin-dashboard-stats',
      title: t('yuiTutorial.steps.stats.title'),
      body: t('yuiTutorial.steps.stats.body'),
      motion: 'ellipse',
      durationMs: 2400,
    },
    {
      targetId: 'plugin-dashboard-metrics',
      title: t('yuiTutorial.steps.metrics.title'),
      body: t('yuiTutorial.steps.metrics.body'),
      motion: 'ellipse',
      durationMs: 2400,
    },
    {
      targetId: 'plugin-dashboard-server',
      title: t('yuiTutorial.steps.server.title'),
      body: t('yuiTutorial.steps.server.body'),
      motion: 'point',
      durationMs: 2200,
    },
    {
      targetId: 'sidebar-plugins',
      title: t('yuiTutorial.steps.plugins.title'),
      body: t('yuiTutorial.steps.plugins.body'),
      route: '/plugins',
      motion: 'click',
      durationMs: 2200,
    },
    {
      targetId: 'plugin-list-workbench',
      title: t('yuiTutorial.steps.pluginWorkbench.title'),
      body: t('yuiTutorial.steps.pluginWorkbench.body'),
      route: '/plugins',
      motion: 'ellipse',
      durationMs: 2400,
    },
    {
      targetId: 'plugin-list-filter-input',
      title: t('yuiTutorial.steps.pluginFilters.title'),
      body: t('yuiTutorial.steps.pluginFilters.body'),
      route: '/plugins',
      durationMs: 2200,
    },
    {
      targetId: 'plugin-list-layout-mode',
      title: t('yuiTutorial.steps.pluginLayout.title'),
      body: t('yuiTutorial.steps.pluginLayout.body'),
      route: '/plugins',
      durationMs: 2200,
    },
    {
      targetId: 'plugin-list-context-menu',
      title: t('yuiTutorial.steps.pluginContextMenu.title'),
      body: t('yuiTutorial.steps.pluginContextMenu.body'),
      route: '/plugins',
      action: 'show-plugin-context-menu',
      waitMs: 360,
      allowMissing: true,
      durationMs: 2600,
    },
    {
      targetId: 'package-manager-root',
      title: t('yuiTutorial.steps.packageManager.title'),
      body: t('yuiTutorial.steps.packageManager.body'),
      route: '/plugins',
      action: 'open-package-panel',
      waitMs: 420,
      durationMs: 2600,
    },
    {
      targetId: 'package-manager-operations',
      title: t('yuiTutorial.steps.packageOperations.title'),
      body: t('yuiTutorial.steps.packageOperations.body'),
      route: '/plugins?tab=packages',
      durationMs: 2400,
    },
    {
      targetId: 'plugin-detail-header',
      title: t('yuiTutorial.steps.pluginDetail.title'),
      body: t('yuiTutorial.steps.pluginDetail.body'),
      route: '/plugins',
      action: 'open-first-plugin-detail',
      waitMs: 700,
      allowMissing: true,
      durationMs: 2400,
    },
    {
      targetId: 'plugin-detail-actions',
      title: t('yuiTutorial.steps.pluginDetailActions.title'),
      body: t('yuiTutorial.steps.pluginDetailActions.body'),
      allowMissing: true,
      durationMs: 2200,
    },
    {
      targetId: 'sidebar-runs',
      title: t('yuiTutorial.steps.runs.title'),
      body: t('yuiTutorial.steps.runs.body'),
      route: '/runs',
      motion: 'click',
      durationMs: 2200,
    },
    {
      targetId: 'runs-list-panel',
      title: t('yuiTutorial.steps.runsList.title'),
      body: t('yuiTutorial.steps.runsList.body'),
      route: '/runs',
      durationMs: 2400,
    },
    {
      targetId: 'runs-detail-panel',
      title: t('yuiTutorial.steps.runsDetail.title'),
      body: t('yuiTutorial.steps.runsDetail.body'),
      route: '/runs',
      durationMs: 2400,
    },
    {
      targetId: 'sidebar-server-logs',
      title: t('yuiTutorial.steps.logs.title'),
      body: t('yuiTutorial.steps.logs.body'),
      route: '/logs/_server',
      motion: 'click',
      durationMs: 2200,
    },
    {
      targetId: 'log-viewer-toolbar',
      title: t('yuiTutorial.steps.logToolbar.title'),
      body: t('yuiTutorial.steps.logToolbar.body'),
      route: '/logs/_server',
      durationMs: 2400,
    },
    {
      targetId: 'log-list',
      title: t('yuiTutorial.steps.logList.title'),
      body: t('yuiTutorial.steps.logList.body'),
      route: '/logs/_server',
      durationMs: 2400,
    },
  ]

  void startPluginDashboardTutorial({
    steps,
    labels: {
      skip: t('yuiTutorial.dismiss'),
      keyboardHint: t('yuiTutorial.keyboardSkipHint'),
    },
  }).catch(error => {
    console.warn('Could not start tutorial', error)
    ElMessage.error(t('messages.operationFailed'))
  })
}

function startAutoRefresh() {
  if (dashboardDisposed || document.hidden) return
  if (isGoodbyeResourceSuspendingOrSuspended()) return
  stopAutoRefresh()
  metricsTimer = window.setInterval(() => {
    if (isGoodbyeResourceSuspendingOrSuspended()) {
      stopAutoRefresh()
      return
    }
    fetchGlobalMetrics()
  }, METRICS_REFRESH_INTERVAL)
}

function stopAutoRefresh() {
  if (metricsTimer) {
    clearInterval(metricsTimer)
    metricsTimer = null
  }
}

function handleGoodbyeResourceState(event: Event) {
  const detail = (event as CustomEvent).detail || {}
  if (detail.suspended || detail.pending || isGoodbyeResourceSuspendingOrSuspended()) {
    stopAutoRefresh()
  } else {
    startAutoRefresh()
  }
}

function handleGoodbyeResourceStorage(event: StorageEvent) {
  if (event.key !== null && event.key !== GOODBYE_RESOURCE_SUSPEND_STORAGE_KEY) return
  if (isGoodbyeResourceSuspendingOrSuspended()) {
    stopAutoRefresh()
  } else {
    startAutoRefresh()
  }
}

function handleVisibilityChange() {
  if (document.hidden) stopAutoRefresh()
  else startAutoRefresh()
}

onMounted(async () => {
  dashboardDisposed = false
  await Promise.all([
    pluginStore.fetchPluginSummaries().catch(error => console.warn('Dashboard plugin list refresh failed:', error)),
    pluginStore.fetchPluginStatus().catch(error => console.warn('Dashboard plugin status refresh failed:', error)),
    fetchServerInfo(),
    fetchGlobalMetrics(),
  ])
  if (dashboardDisposed) return
  window.addEventListener('neko:goodbye-resource-suspend-state', handleGoodbyeResourceState)
  window.addEventListener('storage', handleGoodbyeResourceStorage)
  document.addEventListener('visibilitychange', handleVisibilityChange)
  startAutoRefresh()
})

onUnmounted(() => {
  dashboardDisposed = true
  window.removeEventListener('neko:goodbye-resource-suspend-state', handleGoodbyeResourceState)
  window.removeEventListener('storage', handleGoodbyeResourceStorage)
  document.removeEventListener('visibilitychange', handleVisibilityChange)
  stopAutoRefresh()
})
</script>

<style scoped>
.dashboard {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-5);
  padding: var(--content-padding);
  contain: layout style;
}

.dashboard-hero {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-4);
  padding: var(--nk-s-5);
}

.dashboard-hero__title {
  margin: 0;
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  font: var(--nk-type-page-title);
  letter-spacing: var(--nk-type-page-title-track);
  color: var(--nk-ink);
}

.dashboard-hero__subtitle {
  margin: 6px 0 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}

.dashboard-hero__guide {
  flex-shrink: 0;
}

/* ── Stat cards row ── */
.stats-row {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: var(--nk-s-4);
}

.stat-card {
  position: relative;
  overflow: hidden;
  contain: layout;
  display: flex;
  align-items: center;
  gap: var(--nk-s-4);
  padding: var(--nk-s-4) var(--nk-s-5);
  border-radius: var(--nk-r-card);
  background: var(--nk-card);
  box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow);
}
.stat-card::before {
  content: "";
  position: absolute;
  inset: 0 auto 0 0;
  width: 3px;
  background: var(--stat-accent, var(--nk-primary));
  pointer-events: none;
}

.stat-card__icon {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 42px;
  height: 42px;
  border-radius: 50%;
  flex-shrink: 0;
  color: var(--stat-icon-color, var(--nk-primary-ink));
  background: var(--stat-icon-bg, var(--nk-primary-soft));
}

.stat-card__body {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.stat-card__value {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-2xl);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--nk-ink);
  line-height: 1.1;
}

.stat-card__label {
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  color: var(--nk-ink-2);
  white-space: nowrap;
}

/* Color accents per stat */
.stat-card--total {
  --stat-accent: var(--nk-primary);
  --stat-icon-color: var(--nk-primary-ink);
  --stat-icon-bg: var(--nk-primary-soft);
}
.stat-card--running {
  --stat-accent: var(--nk-ok);
  --stat-icon-color: var(--nk-ok);
  --stat-icon-bg: var(--nk-ok-soft);
}
.stat-card--stopped {
  --stat-accent: var(--nk-ink-3);
  --stat-icon-color: var(--nk-ink-2);
  --stat-icon-bg: var(--nk-surface-sunken);
}
.stat-card--crashed {
  --stat-accent: var(--nk-danger);
  --stat-icon-color: var(--nk-danger);
  --stat-icon-bg: var(--nk-danger-soft);
}

/* ── Main grid ── */
.main-grid {
  display: grid;
  grid-template-columns: 1fr 320px;
  gap: var(--nk-s-4);
  align-items: start;
}

/* ── Panel (shared) ── */
.panel {
  contain: layout;
  padding: var(--nk-s-5);
  border-radius: var(--nk-r-card);
  background: var(--nk-card);
  box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow);
}

.panel__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: var(--nk-s-4);
}

.panel__title {
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
  color: var(--nk-ink);
}

.panel__action {
  width: 30px;
  height: 30px;
  border: var(--nk-stroke) solid var(--nk-edge);
  border-radius: var(--nk-r-pill);
  background: var(--nk-surface-2);
  color: var(--nk-primary-ink-base);
  font-size: var(--nk-fs-md);
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  transition:
    background-color var(--nk-t-base) var(--nk-ease),
    border-color var(--nk-t-base) var(--nk-ease),
    color var(--nk-t-base) var(--nk-ease),
    box-shadow var(--nk-t-base) var(--nk-ease),
    filter var(--nk-t-base) var(--nk-ease),
    transform var(--nk-t-fast) var(--nk-ease);
}

.panel__action:not(:disabled):hover {
  background: var(--nk-secondary-hover-bg);
  border-color: var(--nk-edge);
  color: var(--nk-primary-ink-base);
  filter: var(--nk-hover);
  box-shadow: var(--nk-hover-ring);
}

.panel__action:not(:disabled):active {
  transform: scale(var(--nk-press-sm));
}

.panel__action:disabled {
  opacity: 0.45;
  pointer-events: none;
}

.panel__empty {
  padding: var(--nk-s-8) 0;
  text-align: center;
  color: var(--nk-ink-3);
  font-size: var(--nk-fs-sm);
}

.panel__loading {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--nk-s-2);
  padding: var(--nk-s-8) 0;
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}

.panel__error {
  position: relative;
  overflow: hidden;
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  padding: var(--nk-s-4);
  text-align: left;
  color: var(--nk-warn);
  font-size: var(--nk-fs-sm);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-card);
  border: 1px solid var(--nk-card-edge);
}
.panel__error::before {
  content: "";
  position: absolute;
  inset: 0 auto 0 0;
  width: 3px;
  background: var(--nk-warn);
  pointer-events: none;
}
.panel__error::after {
  content: "";
  order: -1;
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--nk-warn);
}

/* ── Metrics grid ── */
.metrics-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--nk-s-4);
}

/* ── Gauge (ring chart) ── */
.gauge-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--nk-s-2);
  padding: var(--nk-s-4) var(--nk-s-3);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
  border: 1px solid var(--nk-card-edge);
}

.gauge-card__label {
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  color: var(--nk-ink-2);
  text-align: center;
}

.gauge {
  position: relative;
  width: 80px;
  height: 80px;
}

.gauge__svg {
  width: 100%;
  height: 100%;
  transform: rotate(-90deg);
}

.gauge__track {
  fill: none;
  stroke: var(--nk-groove);
  stroke-width: 6;
}

.gauge__fill {
  fill: none;
  stroke-width: 6;
  stroke-linecap: round;
  stroke-dasharray: 213.63; /* 2 * PI * 34 */
  transition: stroke-dashoffset var(--nk-t-slow) var(--nk-ease);
}

.gauge__fill--cpu {
  stroke: var(--nk-primary);
}

.gauge__fill--mem {
  stroke: var(--nk-ok);
}

.gauge__value {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-md);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--nk-ink);
}

/* ── Metric mini cards ── */
.metric-mini {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--nk-s-1);
  padding: var(--nk-s-4) var(--nk-s-3);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
  border: 1px solid var(--nk-card-edge);
}

.metric-mini__icon {
  color: var(--nk-primary-ink);
}

.metric-mini__value {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xl);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--nk-ink);
  line-height: 1.1;
}

.metric-mini__label {
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  color: var(--nk-ink-2);
  text-align: center;
}

/* ── Server info ── */
.server-info {
  display: flex;
  flex-direction: column;
  gap: 0;
}

.server-info__item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: var(--nk-s-3) 0;
  border-bottom: 1px solid var(--nk-line);
}

.server-info__item:last-child {
  border-bottom: none;
  padding-bottom: 0;
}

.server-info__item:first-child {
  padding-top: 0;
}

.server-info__label {
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  color: var(--nk-ink-2);
}

.server-info__value {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--nk-ink);
}

.server-info__badge {
  display: inline-flex;
  align-items: center;
  padding: 3px 10px;
  border-radius: var(--nk-r-pill);
  background: var(--nk-primary-soft);
  color: var(--nk-primary-ink);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  font-family: var(--nk-font-mono);
  letter-spacing: 0;
}

/* ── Spin animation ── */
.spin {
  display: inline-block;
  animation: spin-rotate 0.8s linear infinite;
}

@keyframes spin-rotate {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}

/* ── Responsive ── */
@media (max-width: 1100px) {
  .main-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 768px) {
  .dashboard { padding: var(--content-padding-compact); }

  .dashboard-hero {
    align-items: flex-start;
    flex-direction: column;
  }

  .stats-row {
    grid-template-columns: repeat(2, 1fr);
  }

  .metrics-grid {
    grid-template-columns: 1fr 1fr;
  }
}

@media (max-width: 480px) {
  .stats-row {
    grid-template-columns: 1fr;
  }
}

@media (prefers-reduced-motion: reduce) {
  .gauge__fill,
  .panel__action {
    transition: none;
  }

  .spin {
    animation: none;
  }
}
</style>
