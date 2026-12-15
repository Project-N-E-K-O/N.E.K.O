<template>
  <!-- Plugins · Market: the market's plugins, a page of cards at a time. The head above (search,
       channel, account, the market in a browser) is MarketHeadActions; both read marketView. -->
  <div class="market-panel" data-yui-guide-id="market-panel-root">
    <MarketSubmissionIssue
      v-if="submissionIssue"
      :issue="submissionIssue"
      :busy="marketInstallBusy"
      @dismiss="dismissSubmissionIssue"
      @check="resumeSubmission()"
    />
    <ConsoleEmpty
      v-if="!marketAvailable && !loading"
      :text="w('market.empty.notConfigured')"
      :hint="w('market.empty.notConfiguredHint')"
      data-testid="market-not-configured"
    />

    <template v-else>
      <div class="market-panel__toolrow" data-yui-guide-id="market-panel-toolbar">
        <el-radio-group v-model="category" class="wb-segmented market-panel__categories" :aria-label="w('market.categories')" data-testid="market-categories">
          <el-radio-button v-for="choice in categoryChoices" :key="choice.id" :value="choice.id" :data-category="choice.id">
            {{ choice.label }}
          </el-radio-button>
        </el-radio-group>
        <span class="market-panel__count" data-testid="market-count">{{ w('market.count', { count: totalCount }, totalCount) }}</span>
        <el-select v-model="sortBy" class="market-panel__sort" :aria-label="w('market.sort')" data-testid="market-sort" @change="onSortChange">
          <template #prefix><span class="market-panel__sort-lead">{{ w('market.sort') }}</span></template>
          <el-option v-for="opt in sortOptions" :key="opt.value" :value="opt.value" :label="opt.label" />
        </el-select>
      </div>

      <p v-if="marketInstalled.stale && !marketInstalled.loading" class="market-panel__install-resume" role="alert">
        <span class="market-panel__install-resume-text">{{ t('market.handoff.installedLookupFailed') }}</span>
        <button type="button" class="market-panel__link" @click="yankSweep()">{{ t('market.retry') }}</button>
      </p>

      <!-- An install whose card is not on this page: where it stands, and the way to its details. -->
      <p v-if="showInstallResumeBar" class="market-panel__install-resume" role="status" aria-live="polite">
        <span class="market-panel__install-resume-text" :title="installResumeText">{{ installResumeText }}</span>
        <span class="market-panel__install-resume-percent">{{ installTask.percent }}%</span>
        <button type="button" class="market-panel__link" @click="installTaskDialogVisible = true">{{ t('market.viewInstallProgress') }}</button>
      </p>

      <LoadingSpinner v-if="loading && plugins.length === 0" :loading="true" :text="t('common.loading')" />
      <ConsoleEmpty v-else-if="lastLoadFailed && plugins.length === 0" :text="w('market.empty.loadFailed')" data-testid="market-load-failed">
        <el-button :loading="loading" @click="loadPlugins">{{ w('market.empty.retry') }}</el-button>
      </ConsoleEmpty>
      <ConsoleEmpty v-else-if="filteredByCategory.length === 0" :text="w('market.empty.noResults')" data-testid="market-no-results" />
      <template v-else>
        <div class="market-panel__grid" data-yui-guide-id="market-panel-grid">
          <MarketTile
            v-for="item in pagedItems"
            :key="item.id"
            :plugin="item"
            :action="getMarketAction(item)"
            :awaiting-reply="awaitingReplyByPlugin.get(Number(item.rawId)) || 0"
            :installing="installingId === item.id"
            :upgrading="upgradingId === item.id"
            :yanked="isYanked(item)"
            :progress="progressFor(item)"
            @open="handlePluginClick(item)"
            @install="handleInstall(item)"
            @upgrade="handleUpgrade(item)"
            @progress="installTaskDialogVisible = true"
            @cancel="handleCancelInstall"
          />
        </div>
        <ConsolePager
          v-model:page="currentPage"
          :pages="totalPages"
          :label="w('market.pager.label')"
          :prev-label="w('market.pager.prev')"
          :next-label="w('market.pager.next')"
        />
      </template>
    </template>

    <el-dialog
      v-model="installTaskDialogVisible"
      :title="installTaskTitle"
      width="420px"
      append-to-body
      align-center
      :lock-scroll="true"
      :close-on-click-modal="false"
      :show-close="true"
      @closed="onInstallTaskDialogClosed"
    >
      <MarketInstallProgress />
      <template #footer>
        <el-button
          v-if="!installTask.done"
          text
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

    <MarketPluginDrawer
      v-if="selectedPlugin"
      v-model:visible="detailDialogVisible"
      :plugin="selectedPlugin"
      :channel="userPref.channel"
      :installed="isInstalled(selectedPlugin)"
      :local-version="getLocalInstalledVersion(selectedPlugin)"
      :action="getMarketAction(selectedPlugin)"
      :installing="installingId === selectedPlugin.id"
      :upgrading="upgradingId === selectedPlugin.id"
      @install="handleInstall"
      @upgrade="handleUpgrade"
      @feedback-changed="refreshFeedbackBadges"
    />
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import MarketInstallProgress from '@/components/plugin/MarketInstallProgress.vue'
import MarketSubmissionIssue from '@/components/plugin/MarketSubmissionIssue.vue'
import MarketPluginDrawer from '@/components/plugin/MarketPluginDrawer.vue'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import ConsoleEmpty from '@/components/console/ConsoleEmpty.vue'
import ConsolePager from '@/components/console/ConsolePager.vue'
import MarketTile, { type TileProgress } from '@/components/plugin/console/MarketTile.vue'
import { claimMarketView, loadMarketWebUrl, marketView, releaseMarketView } from '@/components/plugin/console/marketView'
import { usePluginConsoleWords } from '@/components/plugin/console/words'
import {
  fetchMarketCatalog,
  fetchMarketPluginVersions,
  isMarketAvailable,
  type MarketPlugin,
} from '@/api/market'
import { useMarketWorkbench, type MarketWorkbenchItem } from '@/composables/useMarketWorkbench'
import { ensureBridgeToken, MARKET_AUTH_CHANGED_EVENT } from '@/api/marketBridge'
import { fetchMarketFeedback } from '@/api/marketFeedback'
import { forgetHandoff, isStoredTaskOld, storedHandoff } from '@/utils/marketInstallRecovery'
import {
  storedMarketTask,
  storedTaskStillKnown,
} from '@/stores/marketInstallTask'
import { usePluginStore } from '@/stores/plugin'
import { useMarketInstalledStore } from '@/stores/marketInstalled'
import { useMarketInstallFlow } from '@/composables/useMarketInstallFlow'
import type { ResolvedInstallPayload } from '@/utils/marketHandoff'
import { useUserPreferenceStore } from '@/stores/userPreference'
import { narrowMarketChannel } from '@/utils/narrowChannel'
import { normalizeSearchPart } from '@/composables/useGridWorkbench'
import {
  deriveMarketPluginAction,
  inferUnresolvedLocalConflict,
  type MarketPluginAction,
} from '@/utils/marketPluginInstallState'
import { createStaleResponseGuard } from '@/utils/staleResponseGuard'
import {
  localPluginIdentityKeys,
  marketIdentityKeys,
  marketLocalIdentityKeys,
} from '@/utils/marketPluginIdentity'

interface Props {
  /** 外部触发的打开事件，用于切换可见时重新校验状态 */
  active?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  active: true,
})

const { t, te } = useI18n()
const { w } = usePluginConsoleWords()
const pluginStore = usePluginStore()
const marketInstalled = useMarketInstalledStore()
const userPref = useUserPreferenceStore()

const loading = ref(false)
// ``marketAvailable`` is the Market *configuration* flag set once by
// ``isMarketAvailable()`` during initialize. ``lastLoadFailed`` tracks the
// most recent ``loadPlugins`` outcome separately so a transient API error
// does not lock the user out of the panel.
const marketAvailable = ref(false)
const lastLoadFailed = ref(false)
const plugins = ref<MarketPlugin[]>([])
const currentPage = ref(1)
// Four rows of three on the stage.
const pageSize = 12
const detailDialogVisible = ref(false)
const selectedPlugin = ref<MarketWorkbenchItem | null>(null)
const awaitingReplyByPlugin = ref(new Map<number, number>())
let feedbackRequest: AbortController | undefined
let badgesMounted = false

async function refreshFeedbackBadges() {
  feedbackRequest?.abort()
  awaitingReplyByPlugin.value = new Map()
  if (!badgesMounted || !props.active || !marketAvailable.value) return
  const request = new AbortController()
  feedbackRequest = request
  try {
    const feedback = await fetchMarketFeedback({ kind: 'all', status: 'all', limit: 1 }, request.signal)
    if (request.signal.aborted) return
    awaitingReplyByPlugin.value = new Map(feedback.by_plugin.map(row => [row.plugin_id, row.awaiting_reply_total]))
  } catch {
    // Guest catalog browsing is independent of the signed-in feedback summary.
  }
}

const {
  installTask,
  installTaskDialogVisible,
  installTaskTitle,
  showInstallResumeBar: canResumeInstall,
  submissionIssue,
  dismissSubmissionIssue,
  resumeSubmission,
  installResumeText,
  marketInstallBusy,
  installingId,
  upgradingId,
  submitMarketInstall,
  runInstallTask,
  handleCancelInstall,
  closeInstallTaskDialog,
  onInstallTaskDialogClosed,
} = useMarketInstallFlow({
  owner: 'panel',
  getLocalInstalledVersion,
  onSyncAfterInstall: () => yankSweep(),
})

// Registry reconciliation invalidates the shared installed projection, regardless
// of whether the market drawer is currently visible. Hidden drawers revalidate
// when reopened; visible ones also refresh their yank warnings here.
watch(() => pluginStore.registryRevision, () => {
  if (props.active) void yankSweep().catch(() => undefined)
})

const showInstallResumeBar = computed(() => (
  canResumeInstall.value && !pagedItems.value.some(item => item.id === installTask.context?.pluginId)
))

/** The install under way, shown on the card it is for (the Market page's own task only). */
function progressFor(item: MarketWorkbenchItem): TileProgress | null {
  if (installTask.owner !== 'panel' || !installTask.running || installTask.context?.pluginId !== item.id) return null
  return {
    percent: installTask.percent,
    stage: installTask.overtime ? t('market.installTakingLonger') : t(installTask.stageLabelKey),
    cancellable: !installTask.task?.cancel_requested && !installTask.cancelling,
  }
}

const sortBy = ref<'created_at' | 'download_count' | 'rating_average' | 'name'>('created_at')
const sortOrder = ref<'asc' | 'desc'>('desc')

// pluginId → 当前装的版本是否已被作者撤回（v2 yank 检测）
const yankedMap = ref<Record<string, boolean>>({})

// 5 分钟内存缓存：避免每次渲染都打 Market versions 接口
const yankCache = new Map<
  string,
  { fetchedAt: number; yankedVersions: Set<string> }
>()
const YANK_TTL_MS = 5 * 60 * 1000

// ─── 本地插件对比：slug / repo plugin_id / lock 三路配对 ───────────
const localPluginKeys = computed(() => localPluginIdentityKeys(pluginStore.pluginSummariesWithStatus))

function isInstalled(plugin: MarketPlugin): boolean {
  if (getInstalledState(plugin)) return true
  return marketLocalIdentityKeys(plugin).some((key) => localPluginKeys.value.has(key))
}

function getInstalledState(plugin: MarketPlugin) {
  return marketInstalled.getInstalledState(plugin)
}

function getMarketAction(plugin: MarketPlugin): MarketPluginAction {
  const state = getInstalledState(plugin)
  const unresolvedLocalConflict = inferUnresolvedLocalConflict(
    marketInstalled.loaded,
    state,
    marketLocalIdentityKeys(plugin).some((key) => localPluginKeys.value.has(key)),
  )
  const action = deriveMarketPluginAction(
    state,
    plugin.version,
    plugin.has_release,
    unresolvedLocalConflict,
  )
  // Preserve known conflicts on a stale snapshot, but don't offer a new install on missing data.
  return marketInstalled.stale && action.kind === 'install' ? { ...action, kind: 'unavailable' } : action
}

// ─── 工作台：过滤 + 分组 + 布局 ───────────────────────────────────
const {
  filterText,
  selectedGroupIds,
  filteredItems,
} = useMarketWorkbench(plugins, { isInstalled })
// The head's search is the workbench's query: names, tags, authors, pinyin, and the old `zone:` / `tag:` words still work.
watch(() => marketView.query, (query) => { filterText.value = query }, { immediate: true })

// ─── 分类：全部、推荐，再按市场的专区（zone）分；只列有插件的专区 ───────────
const ZONE_ORDER = ['game', 'companion', 'function', 'entertainment', 'tool']
const category = ref('all')
const zones = computed(() => {
  const found = new Set(plugins.value.map((plugin) => normalizeSearchPart(plugin.zone)).filter(Boolean))
  return [...found].sort((a, b) => {
    const ia = ZONE_ORDER.indexOf(a)
    const ib = ZONE_ORDER.indexOf(b)
    return (ia < 0 ? ZONE_ORDER.length : ia) - (ib < 0 ? ZONE_ORDER.length : ib) || a.localeCompare(b)
  })
})
const zoneLabel = (zone: string) => {
  const key = `market.zones.${zone}`
  return te(key) ? t(key) : zone
}
const categoryChoices = computed(() => [
  { id: 'all', label: w('installed.filter.all') },
  ...(plugins.value.some((plugin) => plugin.is_recommended) ? [{ id: 'recommended', label: t('market.recommended') }] : []),
  ...zones.value.map((zone) => ({ id: `zone:${zone}`, label: zoneLabel(zone) })),
])
watch(category, (value) => {
  selectedGroupIds.value = [value === 'recommended' ? 'recommended' : 'all']
}, { immediate: true })
// A category whose plugins went away (another channel, or one with no plugins at all) falls back to
// all, judged on a catalog that was read: a new sort or channel empties the list while it loads, and
// that is no reason to drop it (nor is a read that then fails, which leaves the list as it was).
watch(categoryChoices, (choices) => {
  if (loading.value) return
  if (!choices.some((choice) => choice.id === category.value)) category.value = 'all'
})
const filteredByCategory = computed(() => {
  if (!category.value.startsWith('zone:')) return filteredItems.value
  const zone = category.value.slice('zone:'.length)
  return filteredItems.value.filter((plugin) => normalizeSearchPart(plugin.zone) === zone)
})

// ─── 排序 ─────────────────────────────────────────────────────────
const sortOptions = computed(() => [
  { value: 'created_at', label: t('market.sortNewest') },
  { value: 'download_count', label: t('market.sortMostDownloads') },
  { value: 'rating_average', label: t('market.sortTopRated') },
  { value: 'name', label: t('market.sortName') },
])

// ─── 分页：先在完整目录上过滤，再对命中结果分页 ──────────────────
const totalCount = computed(() => filteredByCategory.value.length)
const totalPages = computed(() => Math.ceil(totalCount.value / pageSize))
const pagedItems = computed(() =>
  filteredByCategory.value.slice((currentPage.value - 1) * pageSize, currentPage.value * pageSize),
)

let loadSeq = 0
// 当前 ``plugins`` 对应的查询（channel + 排序）。
let loadedQuery = ''

async function loadPlugins() {
  if (!marketAvailable.value) return
  const mySeq = ++loadSeq
  const query = {
    sort_by: sortBy.value,
    sort_order: sortOrder.value,
    // v2 (R7.3): 全局 channel 偏好透传给 Market；切换后 watcher 会触发重载
    channel: userPref.channel,
  }
  const queryKey = `${query.channel}|${query.sort_by}|${query.sort_order}`
  // 换了 channel 或排序，旧目录就不再对应当前查询：先清空，避免全量目录加载期间
  // 还能从旧卡片安装旧 channel 的版本，加载失败时也能落到可重试的错误态。
  if (queryKey !== loadedQuery) plugins.value = []
  loading.value = true
  try {
    const result = await fetchMarketCatalog(query)
    // 只接受最新一次请求的返回值，避免乱序覆盖
    if (mySeq !== loadSeq) return
    if (result) {
      plugins.value = result
      loadedQuery = queryKey
      lastLoadFailed.value = false
    } else {
      // ``fetchMarketCatalog`` returns null on transient API/network error.
      // Keep ``marketAvailable`` driven by ``isMarketAvailable()`` only so a
      // hiccup here does not freeze the early-return guard below and lock
      // the user into the "not configured" empty state until remount.
      lastLoadFailed.value = true
    }
  } catch {
    if (mySeq === loadSeq) lastLoadFailed.value = true
  } finally {
    if (mySeq === loadSeq) loading.value = false
  }
}

// ─── Installed snapshot + yank detection (R8) ────────────────────────

/**
 * 拉一遍 /market/installed，更新已安装身份索引与 yankedMap。
 *
 * yank 检测策略（R8.1 / R8.5 / R8.6）：
 *   - 同 (plugin_id, channel) 五分钟内复用缓存；
 *   - Market 不可达 / 拉版本失败时静默不更新（不闪红，不抛错）；
 *   - 仅对"已装且 latest_install_source 非空"的条目执行版本表查询。
 */
// Sweeps can overlap (a batch upgrade from the update popup starts one per
// plugin): a late response must not overwrite a newer snapshot, yet a newer
// sweep that fails must not discard an older sweep's valid data either.
const yankSweepGuard = createStaleResponseGuard<'yanked'>()
let pendingYankSweep: { revision: number; channel: 'stable' | 'beta'; promise: Promise<void> } | null = null

function yankSweep(): Promise<void> {
  if (!marketAvailable.value) return Promise.resolve()
  const revision = pluginStore.registryRevision
  const channel = userPref.channel
  // A successful install both changes the registry revision and explicitly
  // awaits reconciliation. They must join the same sweep, including its yank
  // lookups, rather than starting two identical sets of requests.
  if (pendingYankSweep && pendingYankSweep.revision === revision && pendingYankSweep.channel === channel) {
    return pendingYankSweep.promise
  }
  const promise = runYankSweep(revision, channel).finally(() => {
    if (pendingYankSweep?.promise === promise) pendingYankSweep = null
  })
  pendingYankSweep = { revision, channel, promise }
  return promise
}

async function runYankSweep(revision: number, channel: 'stable' | 'beta'): Promise<void> {
  const ticket = yankSweepGuard.begin()
  const installed = await marketInstalled.ensureFresh({ force: true })
  if (installed === null || revision !== pluginStore.registryRevision || channel !== userPref.channel) return
  const uniqueEntries = new Map<string, typeof installed[number]>()
  for (const entry of installed) {
    if (entry.latest_install_source && entry.channel && entry.package_url) {
      uniqueEntries.set(entry.plugin_id.toLowerCase(), entry)
    }
  }
  // Build the next yank map into a local, then atomic-swap below — so a
  // transient `fetchMarketPluginVersions` failure preserves the previous
  // warning (R8.5 "失败静默") instead of clearing every entry's flag until
  // the next successful sweep. Uninstalled plugins drop out naturally
  // because only keys we visit get carried over.
  const previousYanked = yankedMap.value
  const nextYanked: Record<string, boolean> = {}

  for (const entry of uniqueEntries.values()) {
    const pidKey = entry.plugin_id.toLowerCase()
    const marketKey = entry.market_id ? String(entry.market_id).toLowerCase() : ''
    // Query the channel the plugin was actually installed from; otherwise a
    // user who installed a stable version and later switched the global
    // preference to beta would lose the yanked flag on the stable install.
    const narrowedEntryChannel = narrowMarketChannel(entry.channel)
    const entryChannel = narrowedEntryChannel === 'unknown' ? userPref.channel : narrowedEntryChannel
    const cacheKey = `${entry.market_id || entry.plugin_id}::${entryChannel}`
    const cached = yankCache.get(cacheKey)
    let yankedVersions: Set<string>

    if (cached && Date.now() - cached.fetchedAt < YANK_TTL_MS) {
      yankedVersions = cached.yankedVersions
    } else {
      const versions = await fetchMarketPluginVersions(entry.market_id || entry.plugin_id, {
        channel: entryChannel,
        include_yanked: true,
      })
      if (!versions) {
        // Fetch failed — carry the previous flag forward so a known-yanked
        // package doesn't lose its warning on a flaky network.
        const carryPid = previousYanked[pidKey]
        if (carryPid !== undefined) nextYanked[pidKey] = carryPid
        if (marketKey) {
          const carryMarket = previousYanked[marketKey]
          if (carryMarket !== undefined) nextYanked[marketKey] = carryMarket
        }
        continue
      }
      yankedVersions = new Set(
        versions
          .filter((v) => v.yanked_at !== null && v.yanked_at !== undefined)
          .map((v) => v.version),
      )
      yankCache.set(cacheKey, { fetchedAt: Date.now(), yankedVersions })
    }

    const yanked = yankedVersions.has(entry.installed_version)
    nextYanked[pidKey] = yanked
    if (marketKey) nextYanked[marketKey] = yanked
  }

  if (revision !== pluginStore.registryRevision || channel !== userPref.channel) return
  if (!yankSweepGuard.accept('yanked', ticket)) return
  yankedMap.value = nextYanked
}

// ─── 交互：分页、筛选、排序、分组切换 ────────────────────────────

// 筛选和分组都在本地目录上计算，变化后回到第一页即可，无需重新请求。
watch([filterText, category], () => {
  currentPage.value = 1
})

// 已安装状态等变化可能让命中结果变少，当前页不能停在末页之后。
watch(totalPages, (pages) => {
  if (currentPage.value > Math.max(1, pages)) currentPage.value = Math.max(1, pages)
})

// v2 (R7.5): 切换全局 channel 立即重载列表 + 重新跑 yank sweep
watch(
  () => userPref.channel,
  () => {
    currentPage.value = 1
    yankCache.clear()
    yankedMap.value = {}
    loadPlugins()
    yankSweep()
  },
)

function onSortChange() {
  // name 字段默认升序，其他字段默认降序
  sortOrder.value = sortBy.value === 'name' ? 'asc' : 'desc'
  currentPage.value = 1
  loadPlugins()
}

function handlePluginClick(plugin: MarketWorkbenchItem): void {
  selectedPlugin.value = plugin
  detailDialogVisible.value = true
}

async function resolveInstallPayload(
  plugin: MarketWorkbenchItem,
): Promise<ResolvedInstallPayload | null> {
  // v2: Market 接口已经把 latest_version 嵌套对象的所有字段一次性给出，
  // 优先直接用 plugin 上的派生字段；只在数据缺失时才回退到二次拉取
  // /plugins/{id}/versions 拿权威 release 行。
  if (plugin.has_release && plugin.download_url) {
    return {
      package_url: plugin.download_url,
      package_sha256: plugin.latest_package_sha256 || null,
      payload_hash: plugin.latest_payload_hash ?? null,
      version: plugin.version,
      channel: plugin.latest_channel || null,
      published_at: plugin.latest_published_at || null,
    }
  }

  // 兜底：从 /plugins/{id}/versions 拿一行匹配 plugin.version 的版本
  let packageUrl = plugin.download_url || ''
  let packageSha256: string | null = null
  let payloadHash: string | null = null
  let version = plugin.version
  let channel: string | null = plugin.latest_channel || null
  const publishedAt: string | null = plugin.latest_published_at || null

  try {
    const versions = await fetchMarketPluginVersions(plugin.rawId, {
      channel: userPref.channel,
    })
    if (versions && versions.length > 0) {
      const matched =
        versions.find((v) => v.version === plugin.version) ?? versions[0]
      if (matched) {
        packageUrl = matched.package_url || packageUrl
        packageSha256 = matched.package_sha256 || null
        payloadHash = matched.payload_hash ?? null
        version = matched.version || version
        channel = matched.channel || channel
      }
    }
  } catch {
    // 静默降级
  }

  if (!packageUrl) return null
  return {
    package_url: packageUrl,
    package_sha256: packageSha256,
    payload_hash: payloadHash,
    version,
    channel,
    published_at: publishedAt,
  }
}

async function handleInstall(plugin: MarketWorkbenchItem) {
  if (!plugin.has_release) {
    ElMessage.warning(t('market.noVersionAvailable'))
    return
  }
  if (!await marketInstalled.ensureFresh() || getMarketAction(plugin).kind !== 'install') {
    ElMessage.warning(t('market.handoff.installedLookupFailed'))
    return
  }
  await submitMarketInstall(plugin, 'install', () => resolveInstallPayload(plugin))
}

async function handleUpgrade(plugin: MarketWorkbenchItem) {
  if (!plugin.has_release) {
    ElMessage.warning(t('market.noVersionAvailable'))
    return
  }
  if (!await marketInstalled.ensureFresh()) {
    ElMessage.warning(t('market.handoff.installedLookupFailed'))
    return
  }
  const action = getMarketAction(plugin)
  if (action.kind !== 'upgrade' && action.kind !== 'override_builtin') {
    if (action.kind === 'blocked') ElMessage.error(t('market.autoUpgradeBlocked'))
    return
  }
  await submitMarketInstall(plugin, action.kind, () => resolveInstallPayload(plugin), action.effectiveSource)
}

function getLocalInstalledVersion(plugin: MarketPlugin): string | undefined {
  return getInstalledState(plugin)?.installed_version || undefined
}

function isYanked(plugin: MarketWorkbenchItem): boolean {
  for (const key of marketIdentityKeys(plugin)) {
    if (yankedMap.value[key]) return true
  }
  return false
}

/** Set when this page goes: what it was still reading no longer touches what the next one shows. */
let disposed = false
const waitingForSlot = ref(false)

// A previous instance may still be waiting for the POST response when we remount.
// Re-read storage on release: the previous instance may have finished the task.
watch(() => !!(installTask.reservation || installTask.running), (busy) => {
  if (!busy && waitingForSlot.value) void resumeStoredTask()
})

/**
 * An install that was running when the window was reloaded: its progress is picked up again on its
 * card (the task kept running on the server).
 */
async function resumeStoredTask(): Promise<void> {
  // A page that already left does not take the slot: the one shown next picks the task up.
  if (disposed) return
  waitingForSlot.value = false
  const pending = storedHandoff('panel')
  if (pending) {
    if (pending.taskId && isStoredTaskOld(pending.savedAt)) {
      const known = await storedTaskStillKnown(pending.taskId)
      if (disposed || marketInstallBusy.value || storedHandoff('panel')?.requestId !== pending.requestId) return
      if (!known) {
        forgetHandoff(pending.requestId, 'panel')
        return
      }
    }
    if (installTask.reservation || installTask.running) {
      waitingForSlot.value = true
      return
    }
    await resumeSubmission(pending)
    return
  }
  const stored = storedMarketTask()
  if (!stored || marketInstallBusy.value) return
  // Kept over an hour ago: the server may have let it go since, and then there is nothing to tell.
  if (stored.old) {
    if (!(await storedTaskStillKnown(stored.taskId))) return
    if (disposed || marketInstallBusy.value || storedMarketTask()?.taskId !== stored.taskId) return
  }
  // Held like an install from a card: the finished task is kept until its outcome was told and the
  // list caught up (with the slot free, the page would let the finished task go at once).
  if (!installTask.reserve('panel')) return
  marketInstallBusy.value = true
  try {
    await runInstallTask(stored.taskId, stored.context)
  } finally {
    marketInstallBusy.value = false
    installTask.release('panel')
  }
}

async function initialize() {
  const available = await isMarketAvailable()
  if (disposed) return
  marketAvailable.value = available
  // The head's search, channel and account follow this answer (marketView).
  marketView.available = available
  if (available) void loadMarketWebUrl()
  await ensureBridgeToken()
  if (disposed) return
  if (marketAvailable.value) {
    void refreshFeedbackBadges()
    await loadPlugins()
    if (disposed) return
    yankSweep().catch(() => {})
    void resumeStoredTask()
  }
  if (pluginStore.pluginSummariesWithStatus.length === 0) {
    pluginStore.fetchPluginSummaries().catch(() => {})
  }
}

onMounted(() => {
  claimMarketView()
  badgesMounted = true
  window.addEventListener('focus', refreshFeedbackBadges)
  window.addEventListener(MARKET_AUTH_CHANGED_EVENT, refreshFeedbackBadges)
  if (props.active !== false) initialize()
})

onBeforeUnmount(() => {
  disposed = true
  badgesMounted = false
  releaseMarketView()
  // 让在途 loadPlugins 的 mySeq 全部失效
  loadSeq++
  feedbackRequest?.abort()
  window.removeEventListener('focus', refreshFeedbackBadges)
  window.removeEventListener(MARKET_AUTH_CHANGED_EVENT, refreshFeedbackBadges)
})

watch(
  () => props.active,
  (active) => {
    if (!active) {
      void refreshFeedbackBadges()
      return
    }
    if (plugins.value.length === 0 && !loading.value) {
      void initialize()
    } else {
      void refreshFeedbackBadges()
      if (marketInstalled.stale) void yankSweep().catch(() => undefined)
    }
  },
)
</script>

<style scoped>
.market-panel { display: flex; flex-direction: column; min-width: 0; }
.market-panel__toolrow { display: flex; align-items: center; flex-wrap: wrap; gap: var(--nk-s-3) var(--nk-s-4); margin-bottom: var(--nk-s-5); }
.market-panel__count { margin-inline-start: auto; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap; }
/* A quiet select, like the head's filters. */
.market-panel__sort { width: 156px; flex: none; }
.market-panel__sort :deep(.el-select__wrapper) { box-shadow: none; background: transparent; }
.market-panel__sort :deep(.el-select__wrapper:hover),
.market-panel__sort :deep(.el-select__wrapper.is-focused) { box-shadow: 0 0 0 var(--nk-stroke, 1px) var(--nk-primary) inset; background: var(--nk-surface-solid); }
.market-panel__sort-lead { color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap; }
.market-panel__grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: var(--nk-s-5); }
@media (min-width: 1180px) { .market-panel__grid { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
.market-panel__install-resume {
  display: flex; align-items: center; gap: 10px; margin: 0 4px var(--nk-s-5);
  color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track);
}
.market-panel__install-resume-text { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.market-panel__install-resume-percent { font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; }
.market-panel__link {
  padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-primary-ink); font: inherit; font-weight: 500; letter-spacing: inherit;
  text-decoration: underline; text-decoration-color: color-mix(in srgb, var(--nk-primary-ink) 35%, transparent); text-underline-offset: 4px;
}
.market-panel__link:hover { text-decoration-color: currentColor; }
</style>
