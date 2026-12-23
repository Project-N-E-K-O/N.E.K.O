<template>
  <div class="dashboard">
    <!-- ── Frameless briefing header + inline server status strip ── -->
    <header class="dashboard-hero" data-yui-guide-id="plugin-dashboard-hero">
      <div class="dashboard-hero__main">
        <h1 class="dashboard-hero__title">
          <span class="nk-capbox">{{ t('dashboard.title') }}</span>
        </h1>

        <div class="dashboard-server" data-yui-guide-id="plugin-dashboard-server">
          <div v-if="serverInfoLoading && !serverInfo" class="server-meta server-meta--loading">
            <el-icon class="spin" aria-hidden="true"><SpinnerIcon /></el-icon>
            <span class="nk-capbox">{{ t('common.loading') }}</span>
          </div>

          <div
            v-else-if="serverInfoError"
            class="server-alert nk-accent-card nk-accent-card--warn"
            role="status"
          >
            <span class="status-dot status-dot--warn" aria-hidden="true" />
            <span class="server-alert__state nk-capbox">{{ t('dashboard.serviceOffline') }}</span>
            <span class="server-meta__sep" aria-hidden="true">·</span>
            <span class="server-alert__detail nk-capbox">{{ t('dashboard.failedToLoadServerInfo') }}</span>
          </div>

          <div v-else-if="serverInfo" class="server-meta">
            <span class="server-meta__status">
              <span class="status-dot status-dot--ok" aria-hidden="true" />
              <span class="nk-capbox">{{ t('dashboard.serviceOnline') }}</span>
            </span>
            <span class="server-meta__sep" aria-hidden="true">·</span>
            <span class="server-meta__sdk nk-capbox" :title="t('dashboard.sdkVersion')">
              SDK {{ formattedSdkVersion }}
            </span>
            <span class="server-meta__sep" aria-hidden="true">·</span>
            <span class="server-meta__time">
              <span class="nk-capbox">{{ t('dashboard.updateTime') }}</span>
              <span class="server-meta__clock nk-capbox">{{ formattedServerTime }}</span>
            </span>
          </div>

          <div v-else class="server-meta server-meta--muted">
            <span class="status-dot status-dot--off" aria-hidden="true" />
            <span class="nk-capbox">{{ t('dashboard.serviceOffline') }}</span>
          </div>
        </div>
      </div>

      <div class="dashboard-hero__actions">
        <el-button
          class="dashboard-hero__guide"
          data-yui-guide-id="plugin-dashboard-guide-button"
          :title="t('dashboard.tutorialHint')"
          @click="handleStartTutorial"
        >
          {{ t('dashboard.startTutorial') }}
        </el-button>
        <el-button
          circle
          class="dashboard-hero__refresh"
          :aria-label="t('common.refresh')"
          :title="t('common.refresh')"
          :disabled="refreshing"
          @click="handleRefreshAll"
        >
          <el-icon :class="{ spin: refreshing }" aria-hidden="true"><RefreshIcon /></el-icon>
        </el-button>
      </div>
    </header>

    <!-- ── Unified 4-column KPI strip (single .nk-card, 1px hairline dividers) ── -->
    <section
      v-motion="{ preset: 'section', index: 0 }"
      class="stats-strip nk-card"
      data-yui-guide-id="plugin-dashboard-stats"
      :aria-label="t('dashboard.pluginOverview')"
    >
      <div
        v-for="item in statItems"
        :key="item.key"
        class="stat-cell"
        :class="[
          `stat-cell--${item.key}`,
          { 'is-alert': item.alert, 'is-muted': item.muted },
        ]"
      >
        <span class="stat-cell__value">{{ item.value }}</span>
        <span class="stat-cell__label">
          <span
            v-if="item.dot"
            class="status-dot"
            :class="`status-dot--${item.dot}`"
            aria-hidden="true"
          />
          <span class="nk-capbox">{{ item.label }}</span>
        </span>
      </div>
    </section>

    <!-- ── Two-column workspace (1.35fr : 1fr on >= 920px) ── -->
    <div class="main-grid">
      <!-- Left column: Resource meters + top 5 active plugin consumers -->
      <section
        v-motion="{ preset: 'section', index: 1 }"
        class="panel panel--metrics nk-card"
        data-yui-guide-id="plugin-dashboard-metrics"
      >
        <header class="panel__header">
          <h2 class="panel__title">
            <span class="nk-capbox">{{ t('dashboard.globalMetrics') }}</span>
          </h2>
          <span v-if="globalMetrics" class="metrics-threads">
            <span class="metrics-threads__label">{{ t('dashboard.totalThreads') }}</span>
            <span class="metrics-threads__value">{{ globalMetrics.total_threads }}</span>
          </span>
        </header>

        <div v-if="globalMetrics" class="meters">
          <div class="meter-row">
            <div class="meter-row__head">
              <span class="meter-row__label">{{ t('dashboard.totalCpuUsage') }}</span>
              <span class="meter-row__value">{{ cpuDisplay }}</span>
            </div>
            <div
              class="meter-bar"
              role="progressbar"
              :aria-label="t('dashboard.totalCpuUsage')"
              :aria-valuenow="Math.round(cpuClamped)"
              aria-valuemin="0"
              aria-valuemax="100"
            >
              <div
                class="meter-bar__fill meter-bar__fill--cpu"
                :style="{ width: `${cpuBarWidth}%` }"
              />
            </div>
          </div>

          <div class="meter-row">
            <div class="meter-row__head">
              <span class="meter-row__label">{{ t('dashboard.totalMemoryUsage') }}</span>
              <span class="meter-row__value-group">
                <span class="meter-row__value">{{ memDisplay }}</span>
                <span v-if="memPercent > 0" class="meter-row__sub">{{ memPercentDisplay }}</span>
              </span>
            </div>
            <div
              class="meter-bar"
              role="progressbar"
              :aria-label="t('dashboard.totalMemoryUsage')"
              :aria-valuenow="Math.round(memPercent)"
              aria-valuemin="0"
              aria-valuemax="100"
            >
              <div
                class="meter-bar__fill meter-bar__fill--mem"
                :style="{ width: `${memBarWidth}%` }"
              />
            </div>
          </div>
        </div>

        <p v-else class="panel__empty">{{ t('dashboard.noMetricsData') }}</p>

        <div class="panel__section consumers-section">
          <h3 class="panel__subtitle">{{ t('dashboard.topConsumers') }}</h3>

          <ul v-if="topConsumers.length" class="row-list">
            <li v-for="item in topConsumers" :key="item.pluginId" class="row-list__item">
              <button
                v-if="item.known"
                type="button"
                class="consumer-row"
                @click="navigateToPlugin(item.pluginId)"
              >
                <span class="consumer-row__name nk-capbox" :title="item.name">{{ item.name }}</span>
                <span class="consumer-row__metrics">
                  <span class="consumer-row__cpu nk-capbox">{{ item.cpuDisplay }}</span>
                  <span class="consumer-row__mem nk-capbox">{{ item.memDisplay }}</span>
                </span>
                <NekoIcon :icon="iconChevRight" class="row-chevron" />
              </button>
              <div v-else class="consumer-row consumer-row--static">
                <span class="consumer-row__name nk-capbox" :title="item.name">{{ item.name }}</span>
                <span class="consumer-row__metrics">
                  <span class="consumer-row__cpu nk-capbox">{{ item.cpuDisplay }}</span>
                  <span class="consumer-row__mem nk-capbox">{{ item.memDisplay }}</span>
                </span>
              </div>
            </li>
          </ul>

          <p v-else class="consumers-empty">{{ t('dashboard.noActiveMetrics') }}</p>
        </div>
      </section>

      <!-- Right column: Running health + hairline quick navigation -->
      <section
        v-motion="{ preset: 'section', index: 2 }"
        class="panel panel--attention nk-card"
      >
        <header class="panel__header">
          <h2 class="panel__title">
            <span class="nk-capbox">{{ t('dashboard.attentionTitle') }}</span>
          </h2>
        </header>

        <div class="attention-status">
          <div
            v-if="pluginDataLoading && !pluginDataLoaded && !faultyPlugins.length"
            class="health-line health-line--loading"
            role="status"
          >
            <span class="status-dot status-dot--off" aria-hidden="true" />
            <span class="health-line__text nk-capbox">{{ t('common.loading') }}</span>
          </div>

          <div
            v-if="pluginDataError && !pluginDataLoading"
            class="health-line health-line--error"
            role="status"
          >
            <span class="status-dot status-dot--warn" aria-hidden="true" />
            <span class="health-line__text nk-capbox">{{ t('messages.fetchFailed') }}</span>
          </div>

          <template v-if="faultyPlugins.length">
            <div v-if="crashedPlugins.length" class="crashed-banner" role="alert">
              <button
                type="button"
                class="crashed-banner__btn"
                @click="handleCrashedBannerClick"
              >
                <span class="status-dot status-dot--danger" aria-hidden="true" />
                <span class="crashed-banner__text nk-capbox">
                  {{ t('dashboard.crashedAlert', { count: crashedPlugins.length }) }}
                </span>
              </button>
            </div>
            <div v-else class="crashed-banner" role="alert">
              <span class="status-dot status-dot--danger" aria-hidden="true" />
              <span class="crashed-banner__text nk-capbox">
                {{ faultBannerLabel }}
              </span>
            </div>
            <ul class="row-list row-list--crashed">
              <li v-for="plugin in faultyPlugins" :key="plugin.id" class="row-list__item">
                <button
                  type="button"
                  class="crashed-row"
                  @click="navigateToPlugin(plugin.id)"
                >
                  <span class="status-dot status-dot--danger" aria-hidden="true" />
                  <span class="crashed-row__name nk-capbox" :title="plugin.name">{{ plugin.name }}</span>
                  <span v-if="plugin.status !== PluginStatus.CRASHED" class="crashed-row__status nk-capbox">
                    {{ t(plugin.status === 'source_missing' ? 'status.sourceMissing' : 'status.loadFailed') }}
                  </span>
                  <NekoIcon :icon="iconChevRight" class="row-chevron" />
                </button>
              </li>
            </ul>
          </template>

          <div
            v-else-if="pluginDataLoaded && !pluginDataError && totalPlugins === 0"
            class="health-line health-line--empty"
          >
            <span class="status-dot status-dot--off" aria-hidden="true" />
            <span class="health-line__text nk-capbox">{{ t('common.noData') }}</span>
          </div>

          <div v-else-if="pluginDataLoaded && !pluginDataError" class="health-line">
            <span class="status-dot status-dot--ok" aria-hidden="true" />
            <span class="health-line__text nk-capbox">{{ t('dashboard.allRunningWell') }}</span>
          </div>
        </div>

        <nav class="panel__section quick-nav" :aria-label="t('dashboard.attentionTitle')">
          <ul class="row-list">
            <li v-for="link in quickLinks" :key="link.to" class="row-list__item">
              <router-link :to="link.to" class="quick-row">
                <span class="quick-row__label nk-capbox">{{ link.label }}</span>
                <NekoIcon :icon="iconChevRight" class="row-chevron" />
              </router-link>
            </li>
          </ul>
        </nav>
      </section>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useRouter } from 'vue-router'
import { iconChevRight, iconRefresh, iconSpinner } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { vMotion } from '@/motion/directive'
import { useI18n } from 'vue-i18n'
import { usePluginStore } from '@/stores/plugin'
import { useMetricsStore } from '@/stores/metrics'
import { getServerInfo } from '@/api/plugins'
import { startPluginDashboardTutorial } from '@/tutorialBootstrap'
import { acquireSidebarGuideReveal } from '@/composables/useSidebarRuntimeState'
import type { PluginDashboardLocalTutorialStep } from '@/yui-guide-runtime'
import { ElMessage } from 'element-plus'
import { PluginStatus, METRICS_REFRESH_INTERVAL } from '@/utils/constants'
import type { ServerInfo, GlobalMetrics } from '@/types/api'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import dayjs from 'dayjs'
const RefreshIcon = nekoElIcon(iconRefresh)
const SpinnerIcon = nekoElIcon(iconSpinner)

const { t } = useI18n()
const router = useRouter()
const pluginStore = usePluginStore()
const metricsStore = useMetricsStore()

const serverInfo = ref<ServerInfo | null>(null)
const serverInfoLoading = ref(false)
const serverInfoError = ref(false)
const initialSnapshotsReady = Boolean(
  pluginStore.pluginSummarySnapshotLoaded && pluginStore.pluginStatusSnapshotLoaded,
)
const pluginSummariesLoaded = ref(Boolean(pluginStore.pluginSummarySnapshotLoaded))
const pluginDataLoaded = ref(initialSnapshotsReady)
const pluginDataLoading = ref(!initialSnapshotsReady)
const pluginDataError = ref(false)
const metricsLoading = ref(false)
const refreshing = ref(false)
const globalMetrics = ref<GlobalMetrics | null>(null)
let metricsTimer: number | null = null
let dashboardDisposed = false
let serverInfoSeq = 0
let metricsSeq = 0
let pluginLoadSeq = 0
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

// ── Computed plugin counts & status ───────────────────────────────────

const totalPlugins = computed(() => pluginStore.pluginSummaries.length)

const statusSummary = computed(() => {
  const counts = { running: 0, stopped: 0, crashed: 0 }
  const crashed: Array<{ id: string; name: string }> = []
  const faulty: Array<{ id: string; name: string; status: string }> = []
  for (const plugin of pluginStore.pluginSummariesWithStatus) {
    if (plugin.status === PluginStatus.RUNNING) {
      counts.running += 1
    } else if (plugin.status === PluginStatus.STOPPED) {
      counts.stopped += 1
    } else if (plugin.status === PluginStatus.CRASHED) {
      counts.crashed += 1
      const entry = { id: plugin.id, name: plugin.name || plugin.id }
      crashed.push(entry)
      faulty.push({ ...entry, status: plugin.status })
    } else if (plugin.status === PluginStatus.LOAD_FAILED || plugin.status === 'source_missing') {
      faulty.push({ id: plugin.id, name: plugin.name || plugin.id, status: plugin.status })
    }
  }
  return { counts, crashed, faulty }
})

const runningCount = computed(() => statusSummary.value.counts.running)
const stoppedCount = computed(() => statusSummary.value.counts.stopped)
const crashedCount = computed(() => statusSummary.value.counts.crashed)
const crashedPlugins = computed(() => statusSummary.value.crashed)
const faultyPlugins = computed(() => statusSummary.value.faulty)
const faultBannerLabel = computed(() => {
  const hasLoadFailed = faultyPlugins.value.some((p) => p.status === PluginStatus.LOAD_FAILED)
  const hasSourceMissing = faultyPlugins.value.some((p) => p.status === 'source_missing')
  if (hasLoadFailed && hasSourceMissing) {
    return `${t('status.loadFailed')} · ${t('status.sourceMissing')}`
  }
  return t(hasSourceMissing ? 'status.sourceMissing' : 'status.loadFailed')
})

const statItems = computed(() => [
  {
    key: 'running',
    value: runningCount.value,
    label: t('dashboard.running'),
    dot: 'ok' as const,
    alert: false,
    muted: false,
  },
  {
    key: 'stopped',
    value: stoppedCount.value,
    label: t('dashboard.stopped'),
    dot: null,
    alert: false,
    muted: false,
  },
  {
    key: 'total',
    value: totalPlugins.value,
    label: t('dashboard.totalPlugins'),
    dot: null,
    alert: false,
    muted: false,
  },
  {
    key: 'crashed',
    value: crashedCount.value,
    label: t('dashboard.crashed'),
    dot: crashedCount.value > 0 ? ('danger' as const) : null,
    alert: crashedCount.value > 0,
    muted: crashedCount.value === 0,
  },
])

// ── Server meta formatting ────────────────────────────────────────────

const formattedSdkVersion = computed(() => {
  const raw = serverInfo.value?.sdk_version?.trim()
  if (!raw) return '—'
  if (/^v\d/i.test(raw)) return raw
  if (/^\d/.test(raw)) return `v${raw}`
  return raw
})

const formattedServerTime = computed(() => {
  const time = serverInfo.value?.time
  if (!time) return '—'
  const parsed = dayjs(time)
  return parsed.isValid() ? parsed.format('HH:mm:ss') : '—'
})

// ── Resource meter formatting ─────────────────────────────────────────

function sanitizeNonNegative(value: number | undefined | null): number {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : 0
}

function formatCpuPercent(percent: number): string {
  return `${sanitizeNonNegative(percent).toFixed(1)}%`
}

function formatMemoryMb(mb: number): string {
  const safe = sanitizeNonNegative(mb)
  if (safe >= 1024) return `${(safe / 1024).toFixed(1)} GB`
  if (safe > 0 && safe < 1) return `${safe.toFixed(1)} MB`
  return `${Math.round(safe)} MB`
}

const cpuRaw = computed(() => sanitizeNonNegative(globalMetrics.value?.total_cpu_percent))
const cpuClamped = computed(() => Math.min(cpuRaw.value, 100))
const cpuBarWidth = computed(() => (cpuClamped.value > 0 ? Math.max(cpuClamped.value, 2) : 0))
const cpuDisplay = computed(() => formatCpuPercent(cpuRaw.value))

const memPercent = computed(() =>
  Math.min(sanitizeNonNegative(globalMetrics.value?.total_memory_percent), 100),
)
const memBarWidth = computed(() => (memPercent.value > 0 ? Math.max(memPercent.value, 2) : 0))
const memDisplay = computed(() => formatMemoryMb(globalMetrics.value?.total_memory_mb ?? 0))
const memPercentDisplay = computed(() => `${memPercent.value.toFixed(1)}%`)

// ── Top 5 resource consumers ──────────────────────────────────────────

const pluginNameById = computed(() => {
  const map = new Map<string, string>()
  for (const plugin of pluginStore.pluginSummaries) {
    if (plugin.id) map.set(plugin.id, plugin.name || plugin.id)
  }
  return map
})

const summariesReady = computed(
  () => pluginSummariesLoaded.value || pluginStore.pluginSummarySnapshotLoaded,
)

const topConsumers = computed(() => {
  const list = Array.isArray(metricsStore.allMetrics) ? metricsStore.allMetrics : []
  return list
    .filter(
      (item) =>
        Boolean(item?.plugin_id) &&
        (item.pid != null ||
          sanitizeNonNegative(item.cpu_percent) > 0 ||
          sanitizeNonNegative(item.memory_mb) > 0),
    )
    .map((item) => {
      const cpu = sanitizeNonNegative(item.cpu_percent)
      const mem = sanitizeNonNegative(item.memory_mb)
      const known = !summariesReady.value || pluginNameById.value.has(item.plugin_id)
      return {
        pluginId: item.plugin_id,
        known,
        name: pluginNameById.value.get(item.plugin_id) || item.plugin_id,
        cpu,
        mem,
        cpuDisplay: formatCpuPercent(cpu),
        memDisplay: formatMemoryMb(mem),
      }
    })
    .sort((a, b) => b.cpu - a.cpu || b.mem - a.mem || a.name.localeCompare(b.name))
    .slice(0, 5)
})

// ── Quick links ───────────────────────────────────────────────────────

const quickLinks = computed(() => [
  { to: '/plugins', label: t('dashboard.quickOpenPlugins') },
  { to: '/plugins/_privacy', label: t('dashboard.quickOpenPrivacy') },
  { to: '/logs/_server', label: t('dashboard.quickOpenLogs') },
])

function navigateToPlugin(pluginId: string) {
  void router.push(`/plugins/${encodeURIComponent(pluginId)}`)
}

function handleCrashedBannerClick() {
  if (crashedPlugins.value.length === 1 && crashedPlugins.value[0]) {
    navigateToPlugin(crashedPlugins.value[0].id)
    return
  }
  void router.push('/plugins')
}

// ── Data fetching ─────────────────────────────────────────────────────

async function fetchPluginData(force = false) {
  const seq = ++pluginLoadSeq
  pluginDataLoading.value = true
  const [summaryResult, statusResult] = await Promise.allSettled([
    force ? pluginStore.fetchPluginSummaries(true) : pluginStore.fetchPluginSummaries(),
    force ? pluginStore.fetchPluginStatus(undefined, true) : pluginStore.fetchPluginStatus(),
  ])
  if (dashboardDisposed || seq !== pluginLoadSeq) return
  let summariesOk = true
  if (summaryResult.status === 'rejected') {
    summariesOk = false
    console.warn('Dashboard plugin list refresh failed:', summaryResult.reason)
  } else {
    pluginSummariesLoaded.value = true
  }
  let statusOk = true
  if (statusResult.status === 'rejected') {
    statusOk = false
    console.warn('Dashboard plugin status refresh failed:', statusResult.reason)
  } else if (statusResult.value === 'failed') {
    statusOk = false
  } else if (statusResult.value === 'superseded' && !pluginStore.pluginStatusSnapshotLoaded) {
    // A concurrent single-plugin mutation clears `pluginStatusSnapshotLoaded` and supersedes
    // our full snapshot query; issue one forced full retry to recover the complete status map.
    try {
      const retryResult = await pluginStore.fetchPluginStatus(undefined, true)
      if (dashboardDisposed || seq !== pluginLoadSeq) return
      statusOk =
        retryResult === 'applied' ||
        (retryResult === 'superseded' && pluginStore.pluginStatusSnapshotLoaded)
    } catch (err) {
      if (dashboardDisposed || seq !== pluginLoadSeq) return
      statusOk = false
      console.warn('Dashboard plugin status retry failed:', err)
    }
  }
  pluginDataLoading.value = false
  if (summariesOk && statusOk) {
    pluginDataLoaded.value = true
    pluginDataError.value = false
  } else {
    pluginDataError.value = true
  }
}

async function fetchServerInfo() {
  const seq = ++serverInfoSeq
  serverInfoLoading.value = true
  serverInfoError.value = false
  try {
    const info = await getServerInfo()
    if (dashboardDisposed || seq !== serverInfoSeq) return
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
    if (!dashboardDisposed && seq === serverInfoSeq) serverInfoError.value = true
  } finally {
    if (!dashboardDisposed && seq === serverInfoSeq) serverInfoLoading.value = false
  }
}

async function fetchGlobalMetrics() {
  const seq = ++metricsSeq
  metricsLoading.value = true
  try {
    const response = await metricsStore.fetchAllMetrics()
    if (dashboardDisposed || seq !== metricsSeq) return
    if (response?.global) {
      globalMetrics.value = response.global
    }
  } catch {
    // silent
  } finally {
    if (!dashboardDisposed && seq === metricsSeq) metricsLoading.value = false
  }
}

async function handleRefreshAll() {
  if (refreshing.value) return
  refreshing.value = true
  try {
    await Promise.all([
      fetchPluginData(true),
      fetchServerInfo(),
      fetchGlobalMetrics(),
    ])
  } finally {
    if (!dashboardDisposed) refreshing.value = false
  }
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
    // The list has no layouts to choose any more; a card's "more" menu took over its right-click menu.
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
    // Packaging is a page of its own now (the developer center's), no drawer of the list.
    {
      targetId: 'package-manager-root',
      title: t('yuiTutorial.steps.packageManager.title'),
      body: t('yuiTutorial.steps.packageManager.body'),
      route: '/packages',
      waitMs: 420,
      durationMs: 2600,
    },
    {
      targetId: 'package-manager-operations',
      title: t('yuiTutorial.steps.packageOperations.title'),
      body: t('yuiTutorial.steps.packageOperations.body'),
      route: '/packages',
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
      // Both ends of the bar: the state beside the name, and what is at the top right.
      targetId: 'plugin-detail-header',
      title: t('yuiTutorial.steps.pluginDetailActions.title'),
      body: t('yuiTutorial.steps.pluginDetailActions.body'),
      allowMissing: true,
      durationMs: 2200,
    },
    // Runs and the server logs are no entries of the sidebar any more: the developer center's rows lead there.
    {
      targetId: 'dev-center-runs',
      title: t('yuiTutorial.steps.runs.title'),
      body: t('yuiTutorial.steps.runs.body'),
      route: '/dev',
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
      targetId: 'dev-center-server-logs',
      title: t('yuiTutorial.steps.logs.title'),
      body: t('yuiTutorial.steps.logs.body'),
      route: '/dev',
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

  const releaseGuideReveal = acquireSidebarGuideReveal()
  void startPluginDashboardTutorial({
    steps,
    labels: {
      skip: t('yuiTutorial.dismiss'),
      keyboardHint: t('yuiTutorial.keyboardSkipHint'),
    },
  })
    .catch((error) => {
      console.warn('Could not start tutorial', error)
      ElMessage.error(t('messages.operationFailed'))
    })
    .finally(() => {
      releaseGuideReveal()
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
    if (!metricsLoading.value) void fetchGlobalMetrics()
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
    fetchPluginData(false),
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
  width: 100%;
  max-width: 1240px;
  margin: 0 auto;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-5);
  padding: var(--content-padding);
  contain: layout style;
}

/* ── Frameless briefing header ── */
.dashboard-hero {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--nk-s-3) var(--nk-s-4);
  padding: var(--nk-s-1) var(--nk-s-1) 0;
}

.dashboard-hero__main {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  min-width: 0;
  flex: 1 1 260px;
}

.dashboard-hero__title {
  margin: 0;
  display: inline-flex;
  align-items: center;
  font: var(--nk-type-page-title);
  letter-spacing: var(--nk-type-page-title-track);
  color: var(--nk-ink);
}

.dashboard-hero__actions {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  flex-shrink: 0;
}

.dashboard-hero__guide {
  flex-shrink: 0;
}

.dashboard-hero__refresh {
  flex-shrink: 0;
}

/* ── Server meta strip ── */
.dashboard-server {
  display: flex;
  align-items: center;
  min-height: 22px;
  max-width: 100%;
}

.server-meta {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-1) var(--nk-s-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.server-meta--loading,
.server-meta--muted {
  color: var(--nk-ink-3);
}

.server-meta__status {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  color: var(--nk-ink);
  font-weight: 500;
}

.server-meta__sep {
  color: var(--nk-ink-3);
}

.server-meta__sdk {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  font-weight: 400;
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

.server-meta__time {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-1);
  color: var(--nk-ink-2);
}

.server-meta__clock {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  color: var(--nk-ink);
}

.server-alert {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-1) var(--nk-s-2);
  max-width: 100%;
  padding: var(--nk-s-2) var(--nk-s-3) var(--nk-s-2) calc(var(--nk-s-3) + 3px);
  border-radius: var(--nk-r-row);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.server-alert__state {
  color: var(--nk-warn);
  font-weight: 500;
}

.server-alert__detail {
  color: var(--nk-ink-2);
}

/* ── Static 8px status dot (no idle pulse per design language §3.5) ── */
.status-dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
  background: var(--nk-ink-3);
}

.status-dot--ok {
  background: var(--nk-ok);
}

.status-dot--warn {
  background: var(--nk-warn);
}

.status-dot--danger {
  background: var(--nk-danger);
}

.status-dot--off {
  background: var(--nk-ink-3);
}

/* ── Unified 4-column KPI strip ── */
.stats-strip {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  padding: var(--nk-s-1) 0;
  contain: layout;
}

.stat-cell {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  min-width: 0;
  padding: var(--nk-s-4) var(--nk-s-5);
}

.stat-cell + .stat-cell::before {
  content: "";
  position: absolute;
  inset: var(--nk-s-4) auto var(--nk-s-4) 0;
  width: 1px;
  background: var(--nk-line);
  pointer-events: none;
}

.stat-cell__value {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-2xl);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  line-height: 1.08;
  color: var(--nk-ink);
}

.stat-cell.is-muted .stat-cell__value {
  color: var(--nk-ink-3);
}

.stat-cell.is-alert .stat-cell__value {
  color: var(--nk-danger);
}

.stat-cell__label {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.stat-cell.is-alert .stat-cell__label {
  color: var(--nk-danger);
  font-weight: 500;
}

/* ── Two-column workspace ── */
.main-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr);
  gap: var(--nk-s-4);
  align-items: start;
}

/* ── Shared panel card (.nk-card + .nk-groupcard cadence) ── */
.panel {
  min-width: 0;
  padding: var(--nk-s-5);
  contain: layout;
}

.panel__header {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--nk-s-2) var(--nk-s-3);
  margin-bottom: var(--nk-s-4);
}

.panel__title {
  margin: 0;
  display: inline-flex;
  align-items: center;
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
  color: var(--nk-ink);
}

.panel__section {
  margin-top: var(--nk-s-5);
  padding-top: var(--nk-s-4);
  border-top: 1px solid var(--nk-line);
}

.panel__subtitle {
  margin: 0 0 var(--nk-s-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-3);
}

.panel__empty {
  margin: 0;
  padding: var(--nk-s-4) 0;
  color: var(--nk-ink-3);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}

/* ── Resource meters (frameless horizontal tracks) ── */
.metrics-threads {
  display: inline-flex;
  align-items: baseline;
  gap: var(--nk-s-2);
}

.metrics-threads__label {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-3);
}

.metrics-threads__value {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-md);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--nk-ink);
}

.meters {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
}

.meter-row {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
}

.meter-row__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--nk-s-3);
}

.meter-row__label {
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  color: var(--nk-ink-2);
}

.meter-row__value-group {
  display: inline-flex;
  align-items: baseline;
  gap: var(--nk-s-2);
}

.meter-row__value {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xl);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  line-height: 1.1;
  color: var(--nk-ink);
}

.meter-row__sub {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--nk-ink-3);
}

.meter-bar {
  width: 100%;
  height: 6px;
  border-radius: var(--nk-r-pill);
  background: var(--nk-groove);
  overflow: hidden;
}

.meter-bar__fill {
  height: 100%;
  border-radius: inherit;
  transition: width var(--nk-t-slow) var(--nk-ease);
}

.meter-bar__fill--cpu {
  background: var(--nk-lit);
}

.meter-bar__fill--mem {
  background: var(--nk-primary);
}

/* ── Shared hairline list (.nk-groupcard feel) ── */
.row-list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.row-list__item + .row-list__item {
  border-top: 1px solid var(--nk-line);
}

.consumer-row,
.crashed-row,
.quick-row {
  box-sizing: border-box;
  display: flex;
  align-items: center;
  gap: var(--nk-s-3);
  width: calc(100% + var(--nk-s-4));
  margin: 2px calc(var(--nk-s-2) * -1);
  padding: 10px var(--nk-s-2);
  border: 0;
  border-radius: var(--nk-r-row);
  background: transparent;
  color: var(--nk-ink);
  font-family: var(--nk-font);
  text-align: left;
  text-decoration: none;
  cursor: pointer;
  transition:
    background-color var(--nk-t-fast) var(--nk-ease),
    color var(--nk-t-fast) var(--nk-ease);
}

.consumer-row:hover,
.quick-row:hover {
  background: var(--nk-primary-soft);
  color: var(--nk-ink);
}

.consumer-row--static {
  cursor: default;
}

.consumer-row--static:hover {
  background: transparent;
}

.crashed-row:hover {
  background: var(--nk-danger-soft);
  color: var(--nk-ink);
}

.consumer-row:focus-visible,
.crashed-row:focus-visible,
.quick-row:focus-visible {
  outline: 2px solid var(--nk-primary);
  outline-offset: -2px;
}

.consumer-row__name,
.crashed-row__name,
.quick-row__label {
  flex: 1 1 auto;
  min-width: 0;
  overflow-x: clip;
  overflow-y: visible;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.consumer-row__name {
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: var(--nk-type-hint-track);
  color: var(--nk-ink);
}

.consumer-row__metrics {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-3);
  flex-shrink: 0;
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
}

.consumer-row__cpu {
  min-width: 46px;
  text-align: right;
  color: var(--nk-ink);
}

.consumer-row__mem {
  min-width: 58px;
  text-align: right;
  color: var(--nk-ink-2);
}

.crashed-row__status {
  flex-shrink: 0;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-danger);
}

.row-chevron {
  flex-shrink: 0;
  width: 16px;
  height: 16px;
  color: var(--nk-ink-3);
  transition: color var(--nk-t-fast) var(--nk-ease);
}

.consumer-row:hover .row-chevron,
.quick-row:hover .row-chevron {
  color: var(--nk-primary-ink);
}

.crashed-row:hover .row-chevron {
  color: var(--nk-danger);
}

.consumers-empty {
  margin: 0;
  padding: var(--nk-s-2) 0 var(--nk-s-1);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  color: var(--nk-ink-3);
}

/* ── Right panel: Health & crashed attention ── */
.attention-status {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
}

.health-line {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  padding: var(--nk-s-1) 0;
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  color: var(--nk-ink-2);
}

.health-line__text {
  color: var(--nk-ink-2);
}

.crashed-banner {
  position: relative;
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  padding: var(--nk-s-2) var(--nk-s-3) var(--nk-s-2) calc(var(--nk-s-3) + 3px);
  border-radius: 0 var(--nk-r-row) var(--nk-r-row) 0;
  background: var(--nk-danger-soft);
  color: var(--nk-danger);
  font: var(--nk-type-hint);
  font-weight: 500;
  letter-spacing: var(--nk-type-hint-track);
}

.crashed-banner::before {
  content: "";
  position: absolute;
  inset: 0 auto 0 0;
  width: 3px;
  border-radius: 2px;
  background: var(--nk-danger);
  pointer-events: none;
}

.crashed-banner__btn {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  width: 100%;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  letter-spacing: inherit;
  text-align: left;
  cursor: pointer;
}

.crashed-banner__btn:focus-visible {
  outline: 2px solid var(--nk-danger);
  outline-offset: 2px;
  border-radius: var(--nk-r-mark);
}

.crashed-banner__text {
  min-width: 0;
}

.row-list--crashed {
  margin-top: var(--nk-s-1);
}

.crashed-row__name {
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  color: var(--nk-ink);
}

.quick-row__label {
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  color: var(--nk-ink);
}

/* ── Spin animation (manual refresh only) ── */
.spin {
  display: inline-block;
  animation: spin-rotate 0.8s linear infinite;
}

@keyframes spin-rotate {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}

/* ── Responsive ── */
@media (max-width: 919px) {
  .main-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 768px) {
  .dashboard {
    padding: var(--content-padding-compact);
    gap: var(--nk-s-4);
  }
}

@media (max-width: 679px) {
  .stats-strip {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    padding: 0;
  }

  .stat-cell {
    padding: var(--nk-s-4);
  }

  .stat-cell:nth-child(odd)::before {
    display: none;
  }

  .stat-cell:nth-child(n + 3) {
    border-top: 1px solid var(--nk-line);
  }
}

@media (prefers-reduced-motion: reduce) {
  .meter-bar__fill,
  .consumer-row,
  .crashed-row,
  .quick-row,
  .row-chevron {
    transition: none;
  }

  .spin {
    animation: none;
  }
}
</style>
