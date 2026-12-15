<template>
  <!-- Plugins · Installed: one card per plugin, three to a row on the stage. The head above
       (search, filter by state, "more") is InstalledHeadActions; both read installedView. -->
  <div class="installed" data-yui-guide-id="plugin-list-workbench">
    <!-- Something to look at: updates waiting, plugins stopped by an error, permissions not decided yet.
         One line of words, not a banner. -->
    <p v-if="attention.updates || attention.errors || attention.undecided" class="installed__attention" role="status" data-testid="installed-attention">
      <i class="installed__attention-dot" aria-hidden="true" />
      <span class="installed__attention-lead">{{ w('installed.attention.lead') }}</span>
      <template v-if="attention.updates">
        <span>{{ w('installed.attention.updates', { count: attention.updates }, attention.updates) }}</span>
        <button type="button" class="installed__link" data-testid="installed-attention-updates" @click="openUpdates">
          {{ w('installed.attention.updatesGo') }}
        </button>
      </template>
      <span v-if="attention.updates && attention.errors" class="installed__attention-sep" aria-hidden="true">·</span>
      <template v-if="attention.errors">
        <span>{{ w('installed.attention.errors', { count: attention.errors }, attention.errors) }}</span>
        <button type="button" class="installed__link" data-testid="installed-attention-errors" @click="installedView.filter = 'error'">
          {{ w('installed.attention.errorsGo') }}
        </button>
      </template>
      <span v-if="attention.undecided && (attention.updates || attention.errors)" class="installed__attention-sep" aria-hidden="true">·</span>
      <template v-if="attention.undecided">
        <span>{{ w('installed.attention.undecided', { count: attention.undecided }, attention.undecided) }}</span>
        <router-link class="installed__link" :to="undecidedTo" data-testid="installed-attention-undecided">
          {{ w('installed.attention.undecidedGo') }}
        </router-link>
      </template>
    </p>

    <!-- A refresh that did not finish while cards are on screen: say so and offer to try again. -->
    <p v-if="hasData && (installedView.failed || installedView.warning)" class="installed__feedback" data-testid="plugin-list-feedback">
      <span>{{ installedView.failed ? t('messages.refreshPartialFailure') : installedView.warning }}</span>
      <button type="button" class="installed__link" :disabled="installedView.pending > 0" @click="refresh('full')">{{ t('market.retry') }}</button>
    </p>

    <!-- Until the list was read once: loading, or why it could not be read. Never "nothing installed". -->
    <LoadingSpinner v-if="!hasData && !installedView.failed" :loading="true" :text="t('common.loading')" />
    <ConsoleEmpty v-else-if="!hasData" :text="t('plugins.listLoadFailed')" data-testid="installed-load-failed">
      <el-button @click="refresh('full')">{{ t('market.retry') }}</el-button>
    </ConsoleEmpty>
    <ConsoleEmpty v-else-if="rawPlugins.length === 0" :text="w('installed.empty')" data-testid="installed-empty">
      <el-button @click="router.push('/market')">{{ w('installed.emptyGo') }}</el-button>
    </ConsoleEmpty>
    <ConsoleEmpty v-else-if="shown.length === 0" :text="w('installed.noMatch')" data-testid="installed-no-match">
      <el-button @click="clearFilters">{{ w('installed.clear') }}</el-button>
    </ConsoleEmpty>
    <div v-else ref="grid" class="installed__grid" data-yui-guide-id="plugin-list-main">
      <PluginTile
        v-for="(plugin, index) in shown"
        :key="plugin.id"
        :class="{ 'installed__located': plugin.id === highlightedPluginId }"
        :ref="index === 0 ? setFirstTile : undefined"
        :plugin="plugin"
        :guide-anchor="index === 0"
        :actions="buildActions(plugin)"
        :has-update="updatable.has(plugin.id)"
        :switching="useSwitch.isBusy(plugin.id)"
        :show-id="sameName.has(plugin.id)"
        @toggle="useSwitch.flip(plugin, $event)"
        @action="runAction($event, plugin)"
      />
    </div>

    <PluginDangerConfirmDialog
      :visible="danger.visible"
      :loading="danger.loading"
      :title="t('plugins.dangerDialog.title')"
      :message="dangerMessage"
      :hint="t('plugins.dangerDialog.hint')"
      :action-label="danger.action?.label || t('plugins.delete')"
      :warning-title="t('plugins.dangerDialog.warningTitle')"
      :cancel-label="t('common.cancel')"
      :loading-label="t('plugins.dangerDialog.loading')"
      :hold-idle-label="t('plugins.dangerDialog.holdIdle')"
      :hold-active-label="t('plugins.dangerDialog.holdActive')"
      @close="closeDanger"
      @confirm="confirmDanger"
    />

    <PluginImportDialog
      v-model:visible="installedView.importOpen"
      @busy-change="installedView.importing = $event"
      @installed="refresh('after-change')"
    />
  </div>
</template>

<script setup lang="ts">
/**
 * The plugins that are installed. What each card offers: open it (the whole card), use it or not
 * (the switch, usePluginUseSwitch), and everything the old right-click menu had (its "more" button;
 * a right click opens the same menu). The head's "more" has checking for updates, importing,
 * refreshing and reloading everything, and one entry kept here for now (packaging).
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessage, ElMessageBox } from 'element-plus'
import { usePluginStore } from '@/stores/plugin'
import { usePluginUpdatesStore } from '@/stores/pluginUpdates'
import { usePluginWorkbench, type PluginWorkbenchItem } from '@/composables/usePluginWorkbench'
import { usePluginListContextActions, type ResolvedPluginListAction } from '@/composables/usePluginListContextActions'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import ConsoleEmpty from '@/components/console/ConsoleEmpty.vue'
import { findDuplicatePluginDisplayNameIds } from '@/utils/pluginDisplay'
import PluginDangerConfirmDialog from '@/components/plugin/PluginDangerConfirmDialog.vue'
import PluginImportDialog from '@/components/plugin/PluginImportDialog.vue'
import PluginTile from '@/components/plugin/console/PluginTile.vue'
import { installedHandoff } from '@/composables/useMarketHandoff'
import { claimInstalledView, ERROR_STATUSES, installedView, refreshInstalled, releaseInstalledView, type RefreshMode } from '@/components/plugin/console/installedView'
import { usePluginUseSwitch } from '@/components/plugin/console/usePluginUseSwitch'
import { usePluginRuntimeChanges } from '@/composables/usePluginRuntimeChanges'
import { usePluginConsoleWords } from '@/components/plugin/console/words'
import { isRequestTimeout } from '@/utils/request'
import { getPendingPermissions } from '@/api/pluginPermissions'
import { resolveLocalizedText } from '@/utils/i18nLabel'
import { validPending } from '@/utils/permissionTab'
import { pendingPlugins } from '@/utils/privacyPage'
import { openExternalUrl } from '@/utils/openExternal'
import { isOpenUiNavigationAction } from '@/utils/pluginListActions'

const router = useRouter()
const grid = ref<HTMLElement | null>(null)
const highlightedPluginId = ref<string | null>(null)
let highlightTimer: ReturnType<typeof setTimeout> | undefined
const { t, locale } = useI18n()
const { w } = usePluginConsoleWords()
const pluginStore = usePluginStore()
const updates = usePluginUpdatesStore()
const useSwitch = usePluginUseSwitch()
const { buildActions, executeAction, shouldUseHoldConfirm } = usePluginListContextActions()
const TUTORIAL_ACTION_EVENT = 'neko:plugin-tutorial:action'

const rawPlugins = computed(() => pluginStore.pluginSummariesWithStatus)
// A scope of its own: the old list's saved choices (type filter, layout) must not hide cards here.
const { filterText, selectedTypes, filteredPurePlugins, filteredAdapters } = usePluginWorkbench(rawPlugins, { scope: 'plugin-installed' })
selectedTypes.value = ['plugin', 'adapter']
// The head's search is the workbench's query: names, descriptions, pinyin, and the old `is:` / `id:` words still work.
watch(() => installedView.query, (query) => { filterText.value = query }, { immediate: true })

// Read once (even if empty): from then on an empty grid is a real "nothing installed".
// Plugins that share a shown name carry their id on the card.
const sameName = computed(() => new Set(findDuplicatePluginDisplayNameIds(rawPlugins.value, locale.value)))
const hasData = computed(() => pluginStore.pluginSummarySnapshotLoaded || rawPlugins.value.length > 0)
const updatable = computed(() => new Set(updates.candidates.map((candidate) => candidate.pluginId)))

function matchesFilter(plugin: PluginWorkbenchItem): boolean {
  const status = plugin.status || 'stopped'
  switch (installedView.filter) {
    case 'running': return status === 'running' || status === 'standby'
    case 'stopped': return status !== 'running' && status !== 'standby' && !ERROR_STATUSES.has(status)
    case 'error': return ERROR_STATUSES.has(status)
    case 'update': return updatable.value.has(plugin.id)
    default: return true
  }
}

// One grid, in the list's own order; adapters carry a small tag instead of a section of their own.
const shown = computed(() => {
  const found = new Map<string, PluginWorkbenchItem>()
  for (const plugin of [...filteredPurePlugins.value, ...filteredAdapters.value]) found.set(plugin.id, plugin)
  return rawPlugins.value
    .map((plugin) => found.get(plugin.id))
    .filter((plugin): plugin is PluginWorkbenchItem => !!plugin && matchesFilter(plugin))
})

const attention = computed(() => ({
  updates: updates.candidates.length,
  errors: rawPlugins.value.filter((plugin) => ERROR_STATUSES.has(plugin.status || '')).length,
  undecided: undecided.value.length,
}))

// Plugins with a permission the user has not decided on yet (the permission overview's "needs you").
const pendingIds = ref<string[]>([])
const undecided = computed(() => pendingIds.value.filter((id) => rawPlugins.value.some((plugin) => plugin.id === id)))
const undecidedTo = computed(() => (undecided.value.length === 1
  ? { path: `/plugins/${encodeURIComponent(undecided.value[0]!)}`, query: { tab: 'permissions' } }
  : '/plugins/_privacy'))
let pendingRead = 0
async function readPending() {
  const read = ++pendingRead
  let answer: unknown = null
  try {
    answer = await getPendingPermissions()
  } catch {
    // Said on the permission overview; here the line just leaves it out.
  }
  // A later read wins over an answer that comes back late.
  if (read !== pendingRead) return
  pendingIds.value = validPending(answer) ? pendingPlugins(answer) : []
}

function openUpdates() {
  void updates.openFromButton()
}

function clearFilters() {
  installedView.query = ''
  installedView.filter = 'all'
}

async function locateInstalledPlugin(result: NonNullable<typeof installedHandoff.value>) {
  const { pluginId } = result
  if (!pluginId || !rawPlugins.value.some(plugin => plugin.id === pluginId)) return
  if (!shown.value.some(plugin => plugin.id === pluginId)) {
    clearFilters()
    ElMessage.info(t('market.handoff.filtersClearedToLocate'))
  }
  clearTimeout(highlightTimer)
  highlightedPluginId.value = pluginId
  await nextTick()
  if (!grid.value || highlightedPluginId.value !== pluginId || installedHandoff.value !== result) return
  const card = grid.value.querySelector<HTMLElement>('.installed__located')
  if (!card) return
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  card.scrollIntoView({
    behavior: reduceMotion ? 'instant' : 'smooth', block: 'center',
  })
  installedHandoff.value = null
  highlightTimer = setTimeout(() => { highlightedPluginId.value = null }, 3000)
}

// Read each time the plugins were (here, or from the page's head): the server knows a new plugin only then.
watch(() => installedView.pending, (pending) => { if (pending === 0) void readPending() }, { flush: 'sync' })

function refresh(mode: RefreshMode) {
  return refreshInstalled(mode, t)
}

// ── The card's menu: same actions and the same hold-to-confirm for removing as the old right-click menu.
type ListPlugin = PluginWorkbenchItem
const danger = reactive({
  visible: false,
  loading: false,
  action: null as ResolvedPluginListAction | null,
  plugin: null as ListPlugin | null,
})
const dangerMessage = computed(() => resolveLocalizedText(
  danger.action?.confirm_message,
  locale.value,
  t('plugins.dangerDialog.deleteMessage', { pluginName: danger.plugin?.displayName || danger.plugin?.name || danger.plugin?.id || '' }),
))

function reportActionError(error: unknown) {
  if (isRequestTimeout(error as never)) return
  const failure = error as { response?: { status?: number; data?: { detail?: string } }; message?: string }
  const status = failure?.response?.status
  // The request layer already reports other HTTP failures.
  if (failure?.response && status !== 401 && status !== 403 && status !== 404) return
  ElMessage.error(failure?.response?.data?.detail || failure?.message || t('messages.requestFailed'))
}

/**
 * A plugin's own "open its page" action without an address of its own: its page in the plugin's
 * details, in this window or in a new one as the action asks (same as the old list's button).
 */
async function openPluginUi(action: ResolvedPluginListAction, plugin: ListPlugin) {
  const confirmMessage = resolveLocalizedText(action.confirm_message, locale.value, '')
  if (confirmMessage) {
    try {
      await ElMessageBox.confirm(confirmMessage, t('common.confirm'), { type: action.danger ? 'warning' : 'info' })
    } catch {
      return
    }
  }
  const fallback = { path: `/plugins/${encodeURIComponent(plugin.id)}`, query: { tab: 'ui' } }
  if (action.open_in === 'same_tab') await router.push(fallback)
  else openExternalUrl(router.resolve(fallback).href)
}

async function runAction(action: ResolvedPluginListAction, plugin: ListPlugin) {
  if (shouldUseHoldConfirm(action)) {
    Object.assign(danger, { visible: true, action, plugin })
    return
  }
  try {
    if (action.source === 'plugin' && isOpenUiNavigationAction(action) && !action.target?.trim()) {
      await openPluginUi(action, plugin)
      return
    }
    await executeAction(action, plugin)
  } catch (error) {
    console.error('Failed to execute plugin action:', error)
    reportActionError(error)
  }
}

function closeDanger() {
  if (danger.loading) return
  Object.assign(danger, { visible: false, action: null, plugin: null })
}

async function confirmDanger() {
  const { action, plugin } = danger
  if (!action || !plugin) return closeDanger()
  danger.loading = true
  try {
    await executeAction(action, plugin)
    Object.assign(danger, { visible: false, action: null, plugin: null })
  } catch (error) {
    console.error('Failed to execute dangerous plugin action:', error)
    reportActionError(error)
  } finally {
    danger.loading = false
  }
}

// Packaging is its own page (in the developer center); the menu entry and old links lead there.
watch(() => installedView.drawer, (drawer) => {
  if (drawer !== 'packages') return
  installedView.drawer = null
  void router.push('/packages')
})

// ── The tutorial of the overview page drives this page through events.
let firstTile: { openMenu: () => void } | null = null
function setFirstTile(tile: unknown) {
  firstTile = (tile as { openMenu?: () => void } | null)?.openMenu ? tile as { openMenu: () => void } : null
}

function handleTutorialAction(event: Event) {
  const action = (event as CustomEvent<{ action?: string }>).detail?.action
  if (action === 'show-plugin-context-menu') {
    firstTile?.openMenu()
  } else if (action === 'open-first-plugin-detail') {
    const first = shown.value[0] || rawPlugins.value[0]
    if (first) void router.push(`/plugins/${encodeURIComponent(first.id)}`)
  } else if (action === 'open-package-panel') {
    void router.push('/packages')
  }
}

// Read before the first paint, so a failure from an earlier visit is not shown in the meantime.
claimInstalledView()
// This page's import dialog is a new one: a busy mark left by a page that went away is not its own.
installedView.importing = false
void refresh('initial-open')
watch([installedHandoff, rawPlugins, () => installedView.pending], ([result, , pending]) => {
  if (result && !pending) void locateInstalledPlugin(result)
}, { immediate: true, flush: 'post' })

const runtimeDirty = ref(false)
const readingRuntime = ref(false)
usePluginRuntimeChanges(() => { runtimeDirty.value = true })
watch([runtimeDirty, readingRuntime, () => installedView.pending], async ([dirty, reading, pending]) => {
  if (!dirty || reading || pending) return
  runtimeDirty.value = false
  readingRuntime.value = true
  try {
    // A withdrawn standby state is only visible in fresh metadata.
    await Promise.allSettled([
      pluginStore.fetchPluginSummaries(true),
      pluginStore.fetchPluginStatus(undefined, true),
      readPending(),
    ])
  } finally {
    readingRuntime.value = false
  }
}, { flush: 'post' })

onMounted(() => {
  window.addEventListener(TUTORIAL_ACTION_EVENT, handleTutorialAction)
})

onBeforeUnmount(() => {
  clearTimeout(highlightTimer)
  window.removeEventListener(TUTORIAL_ACTION_EVENT, handleTutorialAction)
  closeDanger()
  releaseInstalledView()
})
</script>

<style scoped>
.installed { display: flex; flex-direction: column; min-width: 0; }
.installed__located { outline: 2px solid var(--nk-primary-ink-base); outline-offset: -3px; }
@media (prefers-reduced-motion: no-preference) {
  .installed__located { animation: installed-locate 1s ease-in-out 3; }
}
@keyframes installed-locate {
  50% { outline-color: var(--el-color-primary); outline-offset: -1px; }
}
.installed__grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: var(--nk-s-5); }
@media (min-width: 1180px) { .installed__grid { grid-template-columns: repeat(3, minmax(0, 1fr)); } }

/* "Worth a look": one line of words with a small dot, not a colored banner. */
.installed__attention, .installed__feedback {
  display: flex; align-items: center; flex-wrap: wrap; gap: 6px 10px; margin: 0 4px var(--nk-s-5);
  color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track);
}
.installed__attention-dot {
  flex: none; width: 8px; height: 8px; border-radius: 50%;
  background: var(--nk-dot-warn); box-shadow: 0 0 0 3px color-mix(in srgb, var(--nk-dot-warn) 22%, transparent);
}
.installed__attention-lead { color: var(--nk-ink); font-weight: 500; margin-inline-end: 6px; }
.installed__attention-sep { color: var(--nk-ink-3); margin: 0 4px; }
.installed__link {
  display: inline; padding: 0; border: 0; background: none; cursor: pointer;
  color: var(--nk-primary-ink); font: inherit; font-weight: 500; letter-spacing: inherit;
  text-decoration: underline; text-decoration-color: color-mix(in srgb, var(--nk-primary-ink) 35%, transparent); text-underline-offset: 4px;
}
.installed__link:hover { text-decoration-color: currentColor; }
.installed__link:disabled { cursor: default; opacity: .5; }
</style>
