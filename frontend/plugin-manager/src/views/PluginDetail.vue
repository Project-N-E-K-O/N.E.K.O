<template>
  <div
    class="plugin-detail"
    :class="{
      'plugin-detail--fill': isFillTab,
      'plugin-detail--focus': focusActive,
      'plugin-detail--focusable': focusAvailable,
      'config-layout-active': activeTab === 'config',
      'config-page-scroll': activeTab === 'config' && configPageScroll,
    }"
    data-yui-guide-id="plugin-detail-page"
  >
    <!-- Loading 状态 -->
    <div v-if="loading" class="loading-container">
      <el-icon class="is-loading" :size="32"><Loading /></el-icon>
      <span>{{ $t('common.loading') }}</span>
    </div>

    <el-card v-else-if="plugin" data-yui-guide-id="plugin-detail-card">
      <template #header>
        <div class="card-header" data-yui-guide-id="plugin-detail-header">
          <div class="header-left" data-yui-guide-id="plugin-detail-title">
            <el-button :icon="ArrowLeft" data-yui-guide-id="plugin-detail-back" @click="goBack">{{ $t('common.back') }}</el-button>
            <div class="header-title">
              <h2 class="nk-capbox" :title="pluginDisplayText.name">{{ pluginDisplayText.name }}</h2>
            </div>
          </div>
          <div class="header-status">
            <div v-if="surfacesLoading" class="surfaces-loading" role="status" data-testid="surfaces-loading">
              <el-icon class="is-loading" aria-hidden="true"><Loading /></el-icon>
              <span class="surfaces-loading__text">{{ $t('plugins.ui.loading') }}</span>
            </div>
          </div>
          <div class="header-actions" data-yui-guide-id="plugin-detail-actions">
            <PluginActions :plugin-id="pluginId" />
          </div>
        </div>
      </template>

      <div v-if="focusActive" class="focus-bar" data-testid="focus-bar">
        <span class="focus-bar__title" :title="pluginDisplayText.name">{{ pluginDisplayText.name }}</span>
        <el-button
          size="small"
          :icon="ScaleToOriginal"
          :title="$t('plugins.ui.exitFocusHint')"
          data-testid="focus-exit"
          @click="focusRequested = false"
        >{{ $t('plugins.ui.exitFocus') }}</el-button>
      </div>

      <div v-if="!surfacesLoading && surfaceLoadError" class="surfaces-error nk-accent-card nk-accent-card--warn" role="alert" data-testid="surfaces-error">
        <span>{{ surfaceLoadError }}</span>
        <el-button size="small" data-testid="surfaces-retry" @click="retrySurfaces">{{ $t('market.retry') }}</el-button>
      </div>
      <!-- 专注入口挂在主 tab 行右端：它只作用于面板，和 tab 放一起比挤进页头操作区更贴切 -->
      <button
        v-if="focusAvailable"
        type="button"
        class="focus-toggle"
        :title="$t('plugins.ui.focusHint')"
        :aria-label="$t('plugins.ui.focusHint')"
        data-testid="focus-enter"
        @click="focusRequested = true"
      >
        <el-icon aria-hidden="true"><FullScreen /></el-icon>
        <span class="nk-capbox">{{ $t('plugins.ui.focus') }}</span>
      </button>
      <el-tabs :model-value="activeTab" @update:model-value="selectTab" data-yui-guide-id="plugin-detail-tabs">
        <el-tab-pane v-if="displayedPanelSurfaces.length > 0" :label="$t('plugins.ui.panel')" name="panel">
          <div class="surface-section" data-yui-guide-id="plugin-detail-panel">
            <el-alert
              v-if="surfaceWarnings.length > 0"
              class="surface-warning"
              type="warning"
              show-icon
              :closable="false"
            >
              <template #title>{{ $t('plugins.ui.surfaceWarnings') }}</template>
              <ul class="surface-warning__list">
                <li v-for="warning in surfaceWarnings" :key="`${warning.path}:${warning.code}:${warning.message}`">
                  <code>{{ warning.path }}</code>
                  <span>{{ warning.message }}</span>
                </li>
              </ul>
            </el-alert>
            <el-tabs v-if="displayedPanelSurfaces.length > 1" :model-value="activePanelSurfaceId" @update:model-value="selectPanel" type="border-card">
              <el-tab-pane
                v-for="surface in displayedPanelSurfaces"
                :key="surface.id"
                :label="surface.title || surface.id"
                :name="surface.id"
              >
                <HostedSurfaceFrame
                  :ref="(instance) => setPanelSurfaceFrameRef(surface.id, instance)"
                  :plugin-id="pluginId"
                  :surface="surface"
                 
                  :active="isSurfaceActive(surface)"
                  :activation-revision="activationRevisionFor(surface)"
                  @open-logs="openLogsTab"
                  @message="relayHostedSurfaceMessageToStaticUi"
                />
              </el-tab-pane>
            </el-tabs>
            <HostedSurfaceFrame
              v-else
              :ref="(instance) => setPanelSurfaceFrameRef(displayedPanelSurfaces[0]?.id || '', instance)"
              :plugin-id="pluginId"
              :surface="displayedPanelSurfaces[0]!"
             
              :active="isSurfaceActive(displayedPanelSurfaces[0]!)"
              :activation-revision="activationRevisionFor(displayedPanelSurfaces[0]!)"
              @open-logs="openLogsTab"
              @message="relayHostedSurfaceMessageToStaticUi"
            />
          </div>
        </el-tab-pane>

        <el-tab-pane v-if="guideSurfaces.length > 0" :label="$t('plugins.ui.guide')" name="guide">
          <div class="surface-section" data-yui-guide-id="plugin-detail-guide">
            <el-alert
              v-if="surfaceWarnings.length > 0"
              class="surface-warning"
              type="warning"
              show-icon
              :closable="false"
            >
              <template #title>{{ $t('plugins.ui.surfaceWarnings') }}</template>
              <ul class="surface-warning__list">
                <li v-for="warning in surfaceWarnings" :key="`${warning.path}:${warning.code}:${warning.message}`">
                  <code>{{ warning.path }}</code>
                  <span>{{ warning.message }}</span>
                </li>
              </ul>
            </el-alert>
            <el-tabs v-if="guideSurfaces.length > 1" :model-value="activeGuideSurfaceId" @update:model-value="selectGuide" type="border-card">
              <el-tab-pane
                v-for="surface in guideSurfaces"
                :key="surface.id"
                :label="surface.title || surface.id"
                :name="surface.id"
              >
                <HostedSurfaceFrame
                  :plugin-id="pluginId"
                  :surface="surface"
                 
                  :active="isSurfaceActive(surface)"
                  :activation-revision="activationRevisionFor(surface)"
                  :ref="(instance) => setGuideSurfaceFrameRef(surface.id, instance)"
                  @open-logs="openLogsTab"
                  @message="relayHostedSurfaceMessageToStaticUi"
                />
              </el-tab-pane>
            </el-tabs>
            <HostedSurfaceFrame
              v-else
              :plugin-id="pluginId"
              :surface="guideSurfaces[0]!"
             
              :active="isSurfaceActive(guideSurfaces[0]!)"
              :activation-revision="activationRevisionFor(guideSurfaces[0]!)"
              :ref="(instance) => setGuideSurfaceFrameRef(guideSurfaces[0]?.id || '', instance)"
              @open-logs="openLogsTab"
              @message="relayHostedSurfaceMessageToStaticUi"
            />
          </div>
        </el-tab-pane>

        <el-tab-pane :label="$t('plugins.basicInfo')" name="info">
          <div class="info-section" data-yui-guide-id="plugin-detail-info">
            <el-descriptions :column="2" border>
              <el-descriptions-item :label="$t('plugins.id')"><span class="nk-mono">{{ plugin.id }}</span></el-descriptions-item>
              <el-descriptions-item :label="$t('plugins.version')"><span class="nk-mono">{{ plugin.version }}</span></el-descriptions-item>
              <el-descriptions-item :label="$t('market.filterLabels.author')" :span="2">
                {{ authorDisplay || $t('common.noData') }}
              </el-descriptions-item>
              <el-descriptions-item :label="$t('plugins.description')" :span="2">{{ pluginDisplayText.description || $t('common.noData') }}</el-descriptions-item>
              <el-descriptions-item :label="$t('plugins.pluginType')">
                <el-tag size="small" :type="pluginTypeTagType">
                  {{ $t(pluginTypeText) }}
                </el-tag>
              </el-descriptions-item>
              <el-descriptions-item :label="$t('plugins.sdkVersion')"><span class="nk-mono">{{ plugin.sdk_version || $t('common.nA') }}</span></el-descriptions-item>
              <el-descriptions-item :label="$t('plugins.autoStart')">
                <PluginAutoStartSwitch :plugin-id="pluginId" />
              </el-descriptions-item>
              <el-descriptions-item :label="$t('plugins.status')">
                <StatusIndicator :status="pluginStatus" />
              </el-descriptions-item>
            </el-descriptions>

          </div>
        </el-tab-pane>

        <el-tab-pane :label="$t('pluginConsent.title')" name="permissions">
          <PluginPermissions v-if="activeTab === 'permissions'" :key="pluginId" :plugin-id="pluginId" />
        </el-tab-pane>
        <el-tab-pane :label="$t('plugins.entries')" name="entries">
          <div data-yui-guide-id="plugin-detail-entries">
            <EntryList :entries="plugin.entries || []" :plugin-id="pluginId" :plugin-status="pluginStatus" />
          </div>
        </el-tab-pane>

        <el-tab-pane :label="$t('plugins.performance')" name="metrics">
          <div data-yui-guide-id="plugin-detail-metrics">
            <MetricsCard :plugin-id="pluginId" />
          </div>
        </el-tab-pane>

        <el-tab-pane :label="$t('plugins.config')" name="config">
          <div data-yui-guide-id="plugin-detail-config">
            <PluginModelBindings :plugin-id="pluginId" />
            <PluginConfigEditor :plugin-id="pluginId" @layout-mode-change="configPageScroll = $event" />
          </div>
        </el-tab-pane>

        <el-tab-pane :label="$t('plugins.logs')" name="logs">
          <div data-yui-guide-id="plugin-detail-logs">
            <LogViewer :plugin-id="pluginId" />
          </div>
        </el-tab-pane>

      </el-tabs>
    </el-card>

    <EmptyState v-else-if="!loading" :description="$t('plugins.pluginNotFound')" />
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount, provide, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, FullScreen, Loading, ScaleToOriginal } from '@element-plus/icons-vue'
import { usePluginStore } from '@/stores/plugin'
import StatusIndicator from '@/components/common/StatusIndicator.vue'
import PluginActions from '@/components/plugin/PluginActions.vue'
import PluginAutoStartSwitch from '@/components/plugin/PluginAutoStartSwitch.vue'
import EntryList from '@/components/plugin/EntryList.vue'
import MetricsCard from '@/components/metrics/MetricsCard.vue'
import PluginConfigEditor from '@/components/plugin/PluginConfigEditor.vue'
import PluginPermissions from '@/components/plugin/PluginPermissions.vue'
import PluginModelBindings from '@/components/plugin/PluginModelBindings.vue'
import LogViewer from '@/components/logs/LogViewer.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import HostedSurfaceFrame from '@/components/plugin/HostedSurfaceFrame.vue'
import { getPluginUiSurfaceInfo } from '@/api/plugins'
import { resolvePluginDisplayText, type PluginDisplayText } from '@/utils/pluginDisplay'
import { useI18n } from 'vue-i18n'
import type { PluginUiSurface, PluginUiWarning } from '@/types/api'
import {
  PLUGIN_DETAIL_REFRESH_HOSTED_PANELS_KEY,
  SINGLE_HOSTED_PANEL_REFRESH_PASS,
  refreshHostedPanelFrames,
} from '@/views/pluginDetailHostedPanelRefresh'
import { PANEL_HOST_MIN_HEIGHT } from '@/utils/constants'
import { useWorkspaceFocusOwner } from '@/composables/useWorkspaceFocus'
import { useSidebarConfigCompactOwner } from '@/composables/useSidebarRuntimeState'
import { providePluginDisplayPage } from '@/composables/usePluginDisplay'
import { usePluginDisplayDialog } from '@/composables/usePluginDisplayDialog'
import {
  pickPrimaryPanelSurface,
  renderablePanelSurfaces as selectRenderablePanelSurfaces,
} from '@/utils/pluginSurfaces'

const route = useRoute()
const router = useRouter()
const pluginStore = usePluginStore()
const { locale } = useI18n()

// Sibling routes (logs/:id, adapter/:id/ui) share the `id` param, and this
// view stays mounted through the leave transition, so only this route's id
// counts; anywhere else the id is empty and loadDetail() skips loading.
const pluginId = computed(() =>
  route.name === 'PluginDetail' && typeof route.params.id === 'string' ? route.params.id : '',
)
const activeTab = ref('info')
const configPageScroll = ref(false)
const loading = ref(true)
const surfaces = ref<PluginUiSurface[]>([])
const surfaceWarnings = ref<PluginUiWarning[]>([])
const activePanelSurfaceId = ref('')
const activeGuideSurfaceId = ref('')
let userTabIntent = false
function selectTab(value: string | number) { userTabIntent = true; activeTab.value = String(value) }
function selectPanel(value: string | number) { userTabIntent = true; activePanelSurfaceId.value = String(value) }
function selectGuide(value: string | number) { userTabIntent = true; activeGuideSurfaceId.value = String(value) }
type SurfaceMessageReceiver = {
  sendSurfaceMessage: (data: unknown) => void
  refreshContext: () => Promise<void>
}
const panelSurfaceFrameRefs = new Map<string, SurfaceMessageReceiver>()
const guideSurfaceFrameRefs = new Map<string, SurfaceMessageReceiver>()
const surfaceActivationRevisions = ref<Record<string, number>>({})
// 撑满型 tab：面板高度由宿主容器决定，不再拿视口猜（链见 <style> 的
// .plugin-detail--fill）。长内容 tab（info/entries/metrics/config）**不能**进这条链：
// 被压到一屏后，.el-card 默认的 overflow:hidden 会把内容直接裁掉而不是让它滚动。
const fillTabs = new Set(['panel', 'guide', 'logs'])
const isFillTab = computed(() => fillTabs.has(activeTab.value))
const allowedTabs = new Set(['panel', 'guide', 'ui', 'info', 'entries', 'metrics', 'config', 'logs', 'permissions'])
// Focus mode belongs to the panel tab: leaving it (e.g. a surface opening the
// logs tab) also ends focus, so coming back starts with the normal chrome.
const focusRequested = ref(false)
providePluginDisplayPage(focusRequested, () => pluginDisplayText.value.name || pluginId.value)
const { visible: displayDialogVisible } = usePluginDisplayDialog()
const focusActive = computed(() => focusRequested.value && activeTab.value === 'panel')
const focusAvailable = computed(() => activeTab.value === 'panel' && !focusActive.value)
useWorkspaceFocusOwner(focusActive)
const configLayoutActive = computed(() => activeTab.value === 'config')
useSidebarConfigCompactOwner(configLayoutActive)
watch(activeTab, (tab) => {
  if (tab !== 'panel') focusRequested.value = false
})
// Iframe clients forward unhandled Esc through display.exit; this listener
// handles Esc while focus is on the host page.
function exitFocusOnEscape(event: KeyboardEvent) {
  if (event.key === 'Escape' && focusActive.value && !event.defaultPrevented && !displayDialogVisible.value) focusRequested.value = false
}
let currentSurfaceLoadId = 0
let surfaceController: AbortController | null = null
let detailGeneration = 0
let detailMounted = false
const surfacesLoading = ref(false)
const surfaceLoadError = ref('')

const plugin = computed(() => {
  return pluginStore.getPluginById(pluginId.value)
})

const emptyPluginDisplayText: PluginDisplayText = {
  name: '',
  description: '',
  shortDescription: '',
}

const pluginDisplayText = computed(() => {
  return plugin.value ? resolvePluginDisplayText(plugin.value, locale.value) : emptyPluginDisplayText
})

const authorDisplay = computed(() => {
  const author = plugin.value?.author
  if (!author) return ''
  if (author.name && author.email) return `${author.name} <${author.email}>`
  return author.name || author.email || ''
})

const guideSurfaces = computed(() => surfaces.value.filter((surface) => surface.kind === 'guide' || surface.kind === 'docs'))
// 面板的选取判据统一在 utils/pluginSurfaces.ts（适配器界面页用同一份，避免两侧分叉）。
// `auto` 在 manifest 里合法但还没有渲染器，留着它只会用占位块挡住可用的 legacy 静态 UI。
const renderablePanelSurfaces = computed(() => selectRenderablePanelSurfaces(surfaces.value))
// Keep every renderable panel, including the host-generated static `main`
// compatibility surface. The separate legacy "界面" tab is what gets hidden
// when panels exist; filtering main here would make that page unreachable.
const displayedPanelSurfaces = computed(() => renderablePanelSurfaces.value)
// A generated static `main` is inserted before declared panels by the backend.
// Keep it accessible in the list, but let generic `?tab=panel` entry points
// select the first declared hosted panel when one exists.
const defaultPanelSurface = computed(() => pickPrimaryPanelSurface(surfaces.value))
const hasDisplayablePanelSurface = computed(() => displayedPanelSurfaces.value.length > 0)

const isAdapter = computed(() => plugin.value?.type === 'adapter')

// 获取插件类型显示文本
const pluginTypeText = computed(() => {
  if (isAdapter.value) return 'plugins.typeAdapter'
  return 'plugins.pluginTypeNormal'
})

// 获取插件类型标签颜色
const pluginTypeTagType = computed(() => {
  if (isAdapter.value) return 'warning'
  return 'info'
})

// 确保 status 始终是字符串类型
const pluginStatus = computed(() => {
  if (!plugin.value) return 'stopped'
  const status = plugin.value.status
  if (typeof status === 'object' && status !== null) {
    return (status as any).status || 'stopped'
  }
  return typeof status === 'string' ? status : 'stopped'
})

function goBack() {
  router.push('/plugins')
}

function resolveActiveTab(value: unknown): string {
  return typeof value === 'string' && allowedTabs.has(value) ? value : 'info'
}

function resolveDefaultTab(value: unknown): string {
  const requested = resolveActiveTab(value)
  if (requested === 'panel' && !hasDisplayablePanelSurface.value) return 'info'
  if (requested === 'guide' && guideSurfaces.value.length === 0) return 'info'
  if (requested === 'ui' && hasDisplayablePanelSurface.value) return 'panel'
  if (requested === 'ui') return 'info'
  return requested
}

function syncActiveTab(requestedTab: unknown) {
  const nextTab = resolveDefaultTab(requestedTab)
  activeTab.value = nextTab
  if (requestedTab === 'ui' && nextTab !== 'ui') {
    void router.replace({
      query: {
        ...route.query,
        tab: nextTab,
      },
    })
  }
}

function syncSurfaceTabs(useRouteIntent = true) {
  const requestedSurfaceId = useRouteIntent && typeof route.query.surface === 'string' ? route.query.surface : ''
  const requestedTab = resolveActiveTab(route.query.tab)
  if (requestedSurfaceId) {
    const panel = requestedTab !== 'guide'
      ? displayedPanelSurfaces.value.find((surface) => surface.id === requestedSurfaceId)
      : undefined
    if (panel) {
      activePanelSurfaceId.value = panel.id
    }
    const guide = requestedTab !== 'panel'
      ? guideSurfaces.value.find((surface) => surface.id === requestedSurfaceId)
      : undefined
    if (guide) {
      activeGuideSurfaceId.value = guide.id
    }
  }
  if (!displayedPanelSurfaces.value.some(s => s.id === activePanelSurfaceId.value)) activePanelSurfaceId.value = ''
  if (!guideSurfaces.value.some(s => s.id === activeGuideSurfaceId.value)) activeGuideSurfaceId.value = ''
  if (!activePanelSurfaceId.value && defaultPanelSurface.value) {
    activePanelSurfaceId.value = defaultPanelSurface.value.id
  }
  if (!activeGuideSurfaceId.value && guideSurfaces.value[0]) {
    activeGuideSurfaceId.value = guideSurfaces.value[0].id
  }
}

function openLogsTab() {
  activeTab.value = 'logs'
  router.replace({
    query: {
      ...route.query,
      tab: 'logs',
    },
  })
}

function surfaceActivationKey(surface: Pick<PluginUiSurface, 'kind' | 'id'>): string {
  return `${pluginId.value}:${surface.kind}:${surface.id}`
}

function activationRevisionFor(surface: Pick<PluginUiSurface, 'kind' | 'id'>): number {
  return surfaceActivationRevisions.value[surfaceActivationKey(surface)] ?? 0
}

function isSurfaceActive(surface: Pick<PluginUiSurface, 'kind' | 'id'>): boolean {
  if (surface.kind === 'panel') {
    return activeTab.value === 'panel' && activePanelSurfaceId.value === surface.id
  }
  return activeTab.value === 'guide' && activeGuideSurfaceId.value === surface.id
}

function isActivationRevision(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

function openHostedSurfaceFromStaticUi(payload: { pluginId?: string; surfaceId: string; kind?: string; activationRevision?: unknown }) {
  if (payload.pluginId && payload.pluginId !== pluginId.value) return
  let activeSurface: PluginUiSurface | undefined
  let activeSurfaceId = ''
  const preferPanel = payload.kind === 'panel'
  const preferGuide = payload.kind === 'guide' || payload.kind === 'docs'
  const panel = (preferPanel || !preferGuide)
    ? displayedPanelSurfaces.value.find((surface) => surface.id === payload.surfaceId)
    : undefined
  if (panel) {
    activePanelSurfaceId.value = panel.id
    activeSurface = panel
    activeSurfaceId = panel.id
    activeTab.value = 'panel'
  } else {
    const guide = (preferGuide || !preferPanel)
      ? guideSurfaces.value.find((surface) => surface.id === payload.surfaceId)
      : undefined
    if (!guide) return
    activeGuideSurfaceId.value = guide.id
    activeSurface = guide
    activeSurfaceId = guide.id
    activeTab.value = 'guide'
  }
  if (isActivationRevision(payload.activationRevision)) {
    surfaceActivationRevisions.value[surfaceActivationKey(activeSurface)] = payload.activationRevision
  }
  router.replace({
    query: {
      ...route.query,
      tab: activeTab.value,
      surface: activeSurfaceId,
    },
  })
}

function isLegacyOpenSurfaceMessage(data: unknown): data is {
  type: 'neko-study-open-surface'
  payload: { pluginId?: string; surfaceId: string; kind?: string; activationRevision?: unknown }
} {
  if (!data || typeof data !== 'object') return false
  const message = data as { type?: unknown; payload?: unknown }
  if (message.type !== 'neko-study-open-surface' || !message.payload || typeof message.payload !== 'object') return false
  const payload = message.payload as { pluginId?: unknown; surfaceId?: unknown; kind?: unknown; activationRevision?: unknown }
  return typeof payload.surfaceId === 'string'
    && (!payload.pluginId || typeof payload.pluginId === 'string')
    && (!payload.kind || typeof payload.kind === 'string')
}

function setPanelSurfaceFrameRef(surfaceId: string, instance: unknown) {
  if (!surfaceId) return
  const receiver = instance as SurfaceMessageReceiver | null
  if (receiver && typeof receiver.sendSurfaceMessage === 'function') {
    panelSurfaceFrameRefs.set(surfaceId, receiver)
  } else {
    panelSurfaceFrameRefs.delete(surfaceId)
  }
}

function setGuideSurfaceFrameRef(surfaceId: string, instance: unknown) {
  if (!surfaceId) return
  const receiver = instance as SurfaceMessageReceiver | null
  if (receiver && typeof receiver.refreshContext === 'function') {
    guideSurfaceFrameRefs.set(surfaceId, receiver)
  } else {
    guideSurfaceFrameRefs.delete(surfaceId)
  }
}

async function refreshHostedSurfaceContexts(gapsMs?: readonly number[]): Promise<void> {
  // Guides can be hosted-tsx too, and they get a context id just like panels
  // do, so a runtime change leaves them just as stale.
  await refreshHostedPanelFrames([
    ...panelSurfaceFrameRefs.values(),
    ...guideSurfaceFrameRefs.values(),
  ], gapsMs)
}

// Start/stop/reload keeps the retry chain: the plugin process may still be
// booting its UI context provider when the mutation resolves.
provide(PLUGIN_DETAIL_REFRESH_HOSTED_PANELS_KEY, () => refreshHostedSurfaceContexts())

function relayHostedSurfaceMessageToStaticUi(data: unknown) {
  if (isLegacyOpenSurfaceMessage(data)) {
    openHostedSurfaceFromStaticUi(data.payload)
    return
  }
  if (data && typeof data === 'object' && (data as { type?: unknown }).type === 'neko-plugin-context-invalidated') {
    // A plugin that emits this is demonstrably alive and has already finished
    // the mutation it is reporting, so one pass is enough — retrying would
    // just triple the IPC round trips into its process.
    void refreshHostedSurfaceContexts(SINGLE_HOSTED_PANEL_REFRESH_PASS)
    return
  }
  // Hosted surface messages have already been source/origin checked by the
  // frame. Keep every mounted static panel current, including a `main` tab
  // that is temporarily off-screen while a hosted surface is active. Static
  // panels are the only legacy-UI iframe owners; do not mount a duplicate
  // hidden relay for the same /ui/ document.
  for (const surface of displayedPanelSurfaces.value) {
    if (surface.mode === 'static' || surface.mode === 'service') {
      panelSurfaceFrameRefs.get(surface.id)?.sendSurfaceMessage(data)
    }
  }
}

async function fetchSurfaces(): Promise<boolean> {
  surfaceController?.abort('metadata-replaced')
  const controller = new AbortController()
  surfaceController = controller
  const loadId = ++currentSurfaceLoadId
  const currentPluginId = pluginId.value
  const requestLocale = locale.value
  const isCurrent = () => detailMounted && loadId === currentSurfaceLoadId
    && currentPluginId === pluginId.value && requestLocale === locale.value
  surfacesLoading.value = true
  surfaceLoadError.value = ''
  try {
    const info = await getPluginUiSurfaceInfo(currentPluginId, requestLocale, {
      signal: controller.signal, suppressErrorMessage: true, preserveMessagesOn404: true,
    })
    if (!isCurrent()) return false
    surfaces.value = info.surfaces
    surfaceWarnings.value = info.warnings
  } catch (caught: any) {
    if (!isCurrent()) return false
    surfaces.value = []
    const detail = caught?.response?.data?.detail
    surfaceLoadError.value = typeof detail === 'string' && detail
      ? detail
      : (caught?.message || String(caught))
    surfaceWarnings.value = [{ path: 'plugin.ui', code: 'surface_query_failed', message: surfaceLoadError.value }]
  } finally {
    if (surfaceController === controller) surfaceController = null
    if (isCurrent()) surfacesLoading.value = false
  }
  syncSurfaceTabs(!userTabIntent)
  if (!userTabIntent) syncActiveTab(route.query.tab)
  else activeTab.value = resolveDefaultTab(activeTab.value)
  return true
}

async function retrySurfaces() {
  await fetchSurfaces()
}

async function loadDetail() {
  const currentPluginId = pluginId.value
  // Leaving the route empties pluginId while this view is still mounted, and
  // the sync watch below fires first; an empty id must not reach the API
  // (it would request /plugins/undefined or another route's id). Keep the loading state so the
  // leaving page shows no not-found flash, and so a locale change meanwhile
  // takes the full reload path, which lands back here.
  if (!currentPluginId) {
    loading.value = true
    return
  }
  const generation = ++detailGeneration
  const requestLocale = locale.value
  const isCurrent = () => detailMounted && generation === detailGeneration
    && currentPluginId === pluginId.value && requestLocale === locale.value
  loading.value = true
  try {
    await pluginStore.ensurePlugin(currentPluginId)
    if (!isCurrent()) return
    // Basic information and navigation do not wait for /surfaces or an optional
    // renderer. Requests below retain their existing API semantics.
    loading.value = false
    void pluginStore.fetchPluginStatus(currentPluginId)
    await fetchSurfaces()
  } catch (error) {
    // The template falls back to the not-found state once loading clears.
    if (isCurrent()) console.warn(`Failed to load plugin ${currentPluginId}:`, error)
  } finally {
    if (isCurrent()) loading.value = false
  }
}

onMounted(() => {
  detailMounted = true
  window.addEventListener('keydown', exitFocusOnEscape)
  void loadDetail()
})
onBeforeUnmount(() => {
  detailMounted = false
  window.removeEventListener('keydown', exitFocusOnEscape)
  surfaceController?.abort('detail-disposed')
  surfaceController = null
  detailGeneration += 1
  currentSurfaceLoadId += 1
  panelSurfaceFrameRefs.clear()
  guideSurfaceFrameRefs.clear()
})

watch(
  () => [route.query.tab, route.query.surface],
  ([tab]) => {
    userTabIntent = false
    if (surfacesLoading.value) return
    syncSurfaceTabs()
    syncActiveTab(tab)
  },
)

watch(
  () => [pluginId.value, locale.value],
  ([id], previous) => {
    surfaceController?.abort('detail-changed')
    surfaceController = null
    detailGeneration += 1
    currentSurfaceLoadId += 1
    if (id === previous?.[0] && !loading.value) {
      // Locale only: main.ts refreshes the cached detail. Toggling `loading`
      // here would unmount the card and drop config/panel drafts.
      if (detailMounted) void fetchSurfaces()
      return
    }
    userTabIntent = false
    surfaces.value = []
    surfaceWarnings.value = []
    activePanelSurfaceId.value = ''
    activeGuideSurfaceId.value = ''
    activeTab.value = 'info'
    panelSurfaceFrameRefs.clear()
    guideSurfaceFrameRefs.clear()
    surfaceActivationRevisions.value = {}
    if (detailMounted) void loadDetail()
  },
  { flush: 'sync' },
)
</script>

<style scoped>
.plugin-detail {
  padding: var(--content-padding);
  box-sizing: border-box;
}

/* Element Plus transitions every card property, including flex-grow. The
   configuration tab changes the card's flex layout, so limit the transition to
   visual properties and let its height settle in one frame. */
.plugin-detail > :deep(.el-card) {
  transition-property: box-shadow, border-color, background-color;
}

/* Constrain only the configuration tab. Other detail tabs retain page scrolling.
   On very short windows the outer page can still scroll instead of clipping controls. */
.config-layout-active {
  height: 100%;
  min-height: 420px;
  display: flex;
  flex-direction: column;
}
.config-layout-active > :deep(.el-card) {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.config-layout-active > :deep(.el-card > .el-card__header) {
  flex-shrink: 0;
}
.config-layout-active > :deep(.el-card > .el-card__body) {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding-bottom: 0;
}
.config-layout-active :deep([data-yui-guide-id="plugin-detail-tabs"]) {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.config-layout-active
  :deep([data-yui-guide-id="plugin-detail-tabs"] > .el-tabs__header) {
  flex-shrink: 0;
}
.config-layout-active
  :deep([data-yui-guide-id="plugin-detail-tabs"] > .el-tabs__content) {
  flex: 1;
  min-height: 0;
  overflow: hidden;
}
.config-layout-active :deep(#pane-config),
.config-layout-active :deep([data-yui-guide-id="plugin-detail-config"]) {
  height: 100%;
  min-height: 0;
}
.config-layout-active :deep([data-yui-guide-id="plugin-detail-config"]) {
  display: flex;
  flex-direction: column;
}
.config-layout-active :deep(.model-bindings) {
  flex-shrink: 0;
}
/* Model bindings share this tab with the editor. Give the editor only the
   remaining height so its footer stays inside the clipped tab viewport. */
.config-layout-active :deep(.plugin-config-editor) {
  flex: 1;
  height: auto;
}

.config-page-scroll {
  height: auto;
  min-height: 0;
}
.config-page-scroll > :deep(.el-card),
.config-page-scroll > :deep(.el-card > .el-card__body),
.config-page-scroll :deep([data-yui-guide-id="plugin-detail-tabs"]),
.config-page-scroll
  :deep([data-yui-guide-id="plugin-detail-tabs"] > .el-tabs__content) {
  flex: none;
}
.config-page-scroll
  :deep([data-yui-guide-id="plugin-detail-tabs"] > .el-tabs__content) {
  overflow: visible;
}
.config-page-scroll :deep(#pane-config),
.config-page-scroll :deep([data-yui-guide-id="plugin-detail-config"]) {
  height: auto;
}
.config-page-scroll :deep(.plugin-config-editor) {
  flex: none;
}

/* The host sidebar must leave usable space at high zoom. Scope the compact
   rail to this configuration view; keep its link labels accessible. */
@media (max-width: 760px) {
  :global(.app-shell:has(.config-layout-active) > .app-sidebar) {
    width: var(--sidebar-collapsed-width);
  }
  :global(.app-shell:has(.config-layout-active) .sidebar-footer),
  :global(.app-shell:has(.config-layout-active) .sidebar-edge-toggle),
  :global(.app-shell:has(.config-layout-active) .nav-parent-toggle),
  :global(.app-shell:has(.config-layout-active) .nav-group-count) {
    display: none;
  }
  :global(.app-shell:has(.config-layout-active) .sidebar-nav) {
    padding: 10px 10px 16px;
  }
  :global(.app-shell:has(.config-layout-active) :is(.nav-group-toggle, .nav-item, .nav-item--sub)) {
    justify-content: center;
    padding-inline: 0;
    gap: 0;
    --nk-starcorner-size: 7px;
  }
  :global(.app-shell:has(.config-layout-active) .nav-divider) {
    margin-inline: 6px;
  }
  :global(.app-shell:has(.config-layout-active) .nav-item__label),
  :global(.app-shell:has(.config-layout-active) .nav-group-label),
  :global(.app-shell:has(.config-layout-active) .sidebar-customize-btn__label) {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
  }
}

/* ── 专注模式 ─────────────────────────────────────────────────────────────
   面板 tab 里把整个工作区交给插件 UI（网页小游戏要的就是面积）。AppLayout 负责
   藏侧边栏、去外壳内边距；这里藏卡片页头、主 tab 和卡片内边距，只留一个浮动胶囊
   用于退出，平时半透明，悬停或键盘聚焦时才完全显示，尽量不挡游戏。Esc 也能退出。
   全部是样式切换，iframe 不重新挂载，游戏状态不丢。 */
.plugin-detail.plugin-detail--focus {
  padding: 0;
}

.plugin-detail--focus > :deep(.el-card > .el-card__header) {
  display: none;
}

.plugin-detail--focus > :deep(.el-card) {
  border: none;
  border-radius: 0;
  box-shadow: none;
}

.plugin-detail--focus > :deep(.el-card > .el-card__body) {
  padding: 0;
}

/* 只藏主 tab 行；多 surface 的子 tab 是专注时唯一的切换入口，保留 */
.plugin-detail--focus > :deep(.el-card > .el-card__body > .el-tabs > .el-tabs__header) {
  display: none;
}

.plugin-detail--focus .surface-section {
  padding: 0;
}

/* 专注入口：贴在主 tab 行右端，垂直居中于 40px 的 tab 行，样式和 tab 文字同级，
   不和页头的启停按钮抢视觉。tab 行右侧留出它的宽度，窄窗口下 tab 滚动也不会钻到它下面。 */
.plugin-detail--focusable > :deep(.el-card > .el-card__body) {
  position: relative;
}

.plugin-detail--focusable > :deep(.el-card > .el-card__body > .el-tabs > .el-tabs__header) {
  padding-right: 88px;
}

.surfaces-error {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-3);
  margin-bottom: var(--nk-s-3);
  padding: var(--nk-s-2) var(--nk-s-4);
  border-radius: var(--nk-r-ctl);
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}

.surfaces-error > span {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
}

.surfaces-error > span::before {
  content: "";
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--nk-warn);
}

.focus-toggle {
  position: absolute;
  top: calc(var(--el-card-padding) + 6px);
  right: var(--el-card-padding);
  z-index: 2;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 28px;
  padding: 0 10px;
  border: var(--nk-stroke) solid var(--nk-edge);
  border-radius: var(--nk-r-pill);
  background: var(--nk-surface-2);
  color: var(--nk-primary-ink-base);
  font: 500 var(--nk-fs-sm) / 1 var(--nk-font);
  letter-spacing: calc(var(--nk-ls, 1) * .08em);
  cursor: pointer;
  transition:
    color var(--nk-t-base) var(--nk-ease),
    background-color var(--nk-t-base) var(--nk-ease),
    border-color var(--nk-t-base) var(--nk-ease),
    filter var(--nk-t-base) var(--nk-ease),
    box-shadow var(--nk-t-base) var(--nk-ease),
    transform var(--nk-t-fast) var(--nk-ease);
}

.focus-toggle:hover {
  color: var(--nk-primary-ink-base);
  background: var(--nk-secondary-hover-bg);
  border-color: var(--nk-edge);
  filter: var(--nk-hover);
  box-shadow: var(--nk-hover-ring);
}

.focus-toggle:active {
  transform: scale(var(--nk-press));
}

.focus-toggle:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
}

@media (prefers-reduced-motion: reduce) {
  .focus-toggle { transition: none; }
}

.focus-bar {
  position: absolute;
  top: var(--nk-s-2);
  left: 50%;
  transform: translateX(-50%);
  z-index: var(--nk-z-sheet);
  display: flex;
  align-items: center;
  gap: var(--nk-s-3);
  padding: 6px var(--nk-s-3) 6px var(--nk-s-4);
  border-radius: var(--nk-r-pill);
  background: var(--nk-surface-solid);
  border: var(--nk-stroke) solid var(--nk-line-strong);
  box-shadow: var(--nk-shadow-2);
  opacity: 0.35;
  transition: opacity var(--nk-t-base) var(--nk-ease);
}

.focus-bar:hover,
.focus-bar:focus-within {
  opacity: 1;
}

@media (prefers-reduced-motion: reduce) {
  .focus-bar { transition: none; }
}

.focus-bar__title {
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  color: var(--nk-ink);
  max-width: 360px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* ── 撑满型 tab 的高度链 ─────────────────────────────────────────────
   目标：面板高度 = 容器剩余高度，而不是 `100vh - 常量`。

   Element Plus 自己就是这条链的骨架（.el-card 是 flex 列、.el-card__body 是
   flex:1、.el-tabs--top 是 flex 列、.el-tabs__content 是 flex-grow:1），缺的只是
   “一个确定高度”。所以这里只做两件事：给根一个确定高度，并把中间几层的 flex
   传递下去。判据全部来自容器，因此页头/工具栏换行/告警条/连接横幅出现都自动正确。

   两个 overflow 不再需要覆写：下限移到页面根之后，没有任何元素会溢出自己的盒子，
   也就不存在 .el-tabs__content 的 hidden / .el-card 的 hidden 裁掉内容的可能。 */
.plugin-detail--fill {
  height: 100%;
  display: flex;
  flex-direction: column;
  /* 窗口不够高时保持可用尺寸，由 .app-main 滚动（下限放在这里而不是面板上，
     否则面板会溢出卡片被 .el-card 的 overflow:hidden 裁掉） */
  min-height: v-bind('PANEL_HOST_MIN_HEIGHT');
}

.plugin-detail--fill :deep(.el-card) {
  flex: 1 1 0;
  min-height: 0;
}

.plugin-detail--fill :deep(.el-card__body) {
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.plugin-detail--fill :deep(.el-tabs) {
  flex: 1 1 0;
  min-height: 0;
}

.plugin-detail--fill :deep(.el-tab-pane) {
  height: 100%;
  display: flex;
  flex-direction: column;
}

/* 面板的直接宿主：面板自己 height:100% 要有确定高度可依 */
.plugin-detail--fill .surface-section,
.plugin-detail--fill [data-yui-guide-id='plugin-detail-logs'] {
  flex: 1 1 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.loading-container {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-height: 200px;
  gap: var(--nk-s-3);
  color: var(--nk-ink-2);
}

.loading-container .el-icon {
  color: var(--nk-primary-ink);
}

/* /surfaces 加载提示放在标题和操作按钮之间的空隙里。占位盒的基准宽度为 0、可收缩到 0，
   只吃剩余空间，不会挤压标题让它换行；提示比按钮矮，也撑不高标题行。所以提示出现和
   消失都不会让下方标签页上下跳。空间不够时文字截断直至隐藏。多数请求在延迟内就返回，
   提示根本不会露出来。 */
.header-status {
  flex: 1 1 0;
  min-width: 0;
  overflow: hidden;
}

.surfaces-loading {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0 var(--nk-s-3);
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
  line-height: 20px;
  animation: surfaces-loading-in var(--nk-t-base) var(--nk-ease) 300ms both;
}

@media (prefers-reduced-motion: reduce) {
  .surfaces-loading { animation: none; }
}

.surfaces-loading .el-icon {
  flex-shrink: 0;
}

.surfaces-loading__text {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

@keyframes surfaces-loading-in {
  from { opacity: 0; }
  to { opacity: 1; }
}

/* 标题区按 0 基准参与换行判断，只要放得下最小宽度就和按钮同一行，按钮组从不被压缩；
   长名称单行截断（悬停看全名）。窗口窄到连最小宽度都放不下时，按钮组整体换到下一行。
   标题区的增长系数远大于 .header-status，剩余空间先给标题长到 max-content，余下的才留给加载提示。 */
.card-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  row-gap: var(--nk-s-3);
}

.header-left {
  display: flex;
  align-items: center;
  gap: var(--nk-s-3);
  flex: 1000 1 0;
  min-width: 220px;
  max-width: max-content;
}

.header-title {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  min-width: 0;
}

/* 不随标题伸缩；窄屏下最多占满一行，按钮组在这个宽度内自行换行，不伸出卡片。 */
.header-actions {
  flex: none;
  max-width: 100%;
  margin-left: auto;
}

.header-actions :deep(.el-button) {
  max-width: 100%;
}

.header-actions :deep(.el-button > span) {
  min-width: 0;
  overflow-x: clip;
  overflow-y: visible;
  text-overflow: ellipsis;
}

.is-disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.header-left h2 {
  margin: 0;
  min-width: 0;
  font: var(--nk-type-page-title);
  letter-spacing: var(--nk-type-page-title-track);
  color: var(--nk-ink);
  white-space: nowrap;
  overflow-x: clip;
  overflow-y: visible;
  text-overflow: ellipsis;
}

.info-section {
  padding: var(--nk-s-5) 0;
}

.surface-section {
  padding: var(--nk-s-4) 0;
}

.surface-warning {
  margin-bottom: var(--nk-s-3);
}

.surface-warning__list {
  margin: 6px 0 0;
  padding-left: 18px;
}

.surface-warning__list li {
  line-height: 1.7;
}

.surface-warning__list code {
  margin-right: var(--nk-s-2);
  color: var(--nk-warn);
  font-family: var(--nk-font-mono);
  letter-spacing: 0;
}

@media (max-width: 640px) {
  .plugin-detail:not(.plugin-detail--focus) {
    padding: var(--content-padding-compact);
  }

  .plugin-detail:not(.plugin-detail--focus) > :deep(.el-card) {
    --el-card-padding: var(--nk-s-4);
  }
}

</style>
