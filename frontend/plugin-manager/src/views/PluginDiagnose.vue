<template>
  <!-- Developer center · plugin diagnosis: one plugin's own log, its entry points, what it uses of
       the machine, its manifest, and what it is. Another plugin can be chosen at the top. -->
  <div class="diagnose" data-testid="plugin-diagnose">
    <BackLink to="/dev" :label="t('nav.developer')" />
    <header class="diagnose__head">
      <h1 class="diagnose__title">{{ d('diagnose.title') }}</h1>
      <el-select
        :model-value="pluginId"
        class="diagnose__pick"
        filterable
        :aria-label="d('diagnose.pick')"
        :placeholder="d('diagnose.pick')"
        data-testid="diagnose-pick"
        @change="(id: string) => router.push(diagnoseLocation(id, tab))"
      >
        <el-option v-for="option in options" :key="option.id" :value="option.id" :label="option.name" />
      </el-select>
      <template v-if="plugin">
        <StateDot :kind="state.kind" :text="state.text" data-testid="diagnose-state" />
        <div class="diagnose__actions">
          <!-- The raw start / stop / reload: they leave "start with N.E.K.O" as it is. -->
          <PluginActions :plugin-id="pluginId" />
          <router-link class="diagnose__link" :to="`/plugins/${encodeURIComponent(pluginId)}?tab=detail`" data-testid="diagnose-detail">{{ d('diagnose.detail') }}</router-link>
        </div>
      </template>
    </header>

    <div v-if="loading" class="diagnose__loading" role="status">{{ t('common.loading') }}</div>
    <ConsoleEmpty v-else-if="!pluginId" :text="d('diagnose.pick')" data-testid="diagnose-empty" />
    <template v-else-if="!plugin">
      <p class="diagnose__missing" data-testid="diagnose-missing">{{ t('plugins.pluginNotFound') }}</p>
      <!-- Removed, it may have left its log behind. -->
      <div class="nk-card diagnose__paper diagnose__paper--log"><LogViewer :plugin-id="pluginId" standalone /></div>
    </template>
    <template v-else>
      <SectionTabs :model-value="tab" :items="tabs" :label="d('diagnose.title')" :id-prefix="prefix" @update:model-value="choose" />
      <div :id="`${prefix}-panel`" class="diagnose__body" role="tabpanel" :aria-labelledby="`${prefix}-tab-${tab}`">
        <MotionTransition preset="page" :side="side">
          <div :key="tab" class="diagnose__section" :data-section="tab">
            <div v-if="tab === 'logs'" class="nk-card diagnose__paper diagnose__paper--log">
              <LogViewer :plugin-id="pluginId" standalone />
            </div>
            <div v-else-if="tab === 'entries'" class="nk-card diagnose__paper">
              <EntryList :entries="plugin.entries || []" :plugin-id="pluginId" :plugin-status="plugin.status || 'stopped'" />
            </div>
            <div v-else-if="tab === 'metrics'" class="nk-card diagnose__paper"><MetricsCard :plugin-id="pluginId" /></div>
            <div v-else-if="tab === 'manifest'" class="nk-card diagnose__paper">
              <!-- The panel, or the scan's own warnings, could not be read: what could is shown. -->
              <p v-if="manifestFailed" class="diagnose__muted" role="status" data-testid="diagnose-manifest-failed">
                {{ t('pluginConsent.tab.loadFailed') }}
                <el-button size="small" @click="loadManifest">{{ t('pluginConsent.tab.retry') }}</el-button>
              </p>
              <p v-else-if="!panel" class="diagnose__muted" role="status">{{ t('common.loading') }}</p>
              <PermissionDeveloper v-if="panel" :panel="panel" :scan="scan" />
            </div>
            <div v-else class="nk-card diagnose__paper">
              <dl class="diagnose__facts">
                <template v-for="fact in facts" :key="fact.label">
                  <dt>{{ fact.label }}</dt>
                  <dd :class="{ 'is-code': fact.code }">{{ fact.value }}</dd>
                </template>
              </dl>
              <el-button data-testid="diagnose-config-data" @click="dataOpen = true">{{ t('plugins.configUi.configData') }}</el-button>
            </div>
          </div>
        </MotionTransition>
      </div>
      <PluginConfigData v-if="dataEverOpened" v-model:visible="dataOpen" :plugin-id="pluginId" />
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, useId, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import BackLink from '@/components/console/BackLink.vue'
import ConsoleEmpty from '@/components/console/ConsoleEmpty.vue'
import SectionTabs from '@/components/console/SectionTabs.vue'
import StateDot from '@/components/console/StateDot.vue'
import LogViewer from '@/components/logs/LogViewer.vue'
import MetricsCard from '@/components/metrics/MetricsCard.vue'
import EntryList from '@/components/plugin/EntryList.vue'
import PermissionDeveloper from '@/components/plugin/PermissionDeveloper.vue'
import PluginActions from '@/components/plugin/PluginActions.vue'
import PluginConfigData from '@/components/plugin/PluginConfigData.vue'
import { pluginState } from '@/components/plugin/console/pluginState'
import { usePluginConsoleWords } from '@/components/plugin/console/words'
import { DIAGNOSE_TABS, diagnoseLocation, type DiagnoseTab } from '@/components/plugin/detail/pluginRoutes'
import { usePluginDetailWords } from '@/components/plugin/detail/words'
import { useConfigEditorI18n } from '@/composables/useConfigEditorI18n'
import MotionTransition from '@/motion/MotionTransition.vue'
import { getPermissionPanel, type PermissionPanel } from '@/api/pluginPermissions'
import { getPluginScan, type PluginScanRecord } from '@/api/pluginScan'
import { usePermissionStartDialog } from '@/stores/permissionStartDialog'
import { usePluginStore } from '@/stores/plugin'
import { resolvePluginDisplayText } from '@/utils/pluginDisplay'
import { scanPending, validPanel } from '@/utils/permissionTab'

const route = useRoute()
const router = useRouter()
const pluginStore = usePluginStore()
const startDialog = usePermissionStartDialog()
const { locale } = useI18n()
// The "configuration data" words come with the configuration editor's.
const { t } = useConfigEditorI18n()
const { w } = usePluginConsoleWords()
const { d } = usePluginDetailWords()
const prefix = useId()

// One page per plugin (the address keys it). It stays mounted while it fades out, still showing its
// own plugin: by then the route is the next page's.
const pluginId = typeof route.params.id === 'string' ? route.params.id : ''
const isHere = () => route.name === 'PluginDiagnose' && (route.params.id || '') === pluginId
const plugin = computed(() => pluginStore.getPluginById(pluginId))
const nameOf = (entry: NonNullable<typeof plugin.value>) => resolvePluginDisplayText(entry, locale.value).name || entry.id
const options = computed(() => {
  const list = pluginStore.pluginSummariesWithStatus.map((entry) => ({ id: entry.id, name: nameOf(entry) }))
  if (plugin.value && !list.some((entry) => entry.id === pluginId)) list.unshift({ id: pluginId, name: nameOf(plugin.value) })
  return list
})
const state = computed(() => pluginState(plugin.value ?? { id: '', name: '' }, w))

// ── Which part is shown (it is in the address, so a link can name one)
const tabOf = (value: unknown): DiagnoseTab => DIAGNOSE_TABS.find((id) => id === value) ?? 'logs'
const tab = ref<DiagnoseTab>(tabOf(route.query.tab))
const side = ref(0)
const tabs = computed(() => DIAGNOSE_TABS.map((id) => ({ id: id as string, label: d(`diagnose.tabs.${id}`) })))
watch(() => route.query.tab, (value) => {
  if (!isHere()) return
  const next = tabOf(value)
  side.value = Math.sign(DIAGNOSE_TABS.indexOf(next) - DIAGNOSE_TABS.indexOf(tab.value))
  tab.value = next
})
function choose(id: string) {
  void router.replace(diagnoseLocation(pluginId, tabOf(id)))
}

// ── The plugin
const loading = ref(false)
async function load() {
  if (!pluginId) return
  loading.value = !plugin.value
  try {
    await pluginStore.ensurePlugin(pluginId)
    void pluginStore.fetchPluginStatus(pluginId)
  } catch (error) {
    console.warn(`Failed to load plugin ${pluginId}:`, error)
  } finally {
    loading.value = false
  }
  if (tab.value === 'manifest') void loadManifest()
}

// ── Its manifest: read when that part is first shown
const panel = ref<PermissionPanel | null>(null)
const scan = ref<PluginScanRecord | null>(null)
const manifestFailed = ref(false)
let manifestRead = 0
async function loadManifest() {
  if (!pluginId) return
  const read = ++manifestRead
  manifestFailed.value = false
  const failed = Symbol('failed')
  const [nextPanel, nextScan] = await Promise.all([
    getPermissionPanel(pluginId).catch(() => null),
    getPluginScan(pluginId).catch((): typeof failed => failed),
  ])
  // A later read wins over an answer that comes back late.
  if (read !== manifestRead) return
  const valid = validPanel(nextPanel)
  if (valid) panel.value = nextPanel
  if (nextScan !== failed) scan.value = nextScan?.analysis ? nextScan : null
  manifestFailed.value = !valid || nextScan === failed
}
// Looked at again while the scan was still running: there may be more of it by now.
watch(tab, (next) => { if (next === 'manifest' && (!panel.value || manifestFailed.value || scanPending(panel.value))) void loadManifest() })
// Answers given in the review before a start (its "start" button is here too).
watch(() => startDialog.saved, (saved) => { if (saved?.pluginId === pluginId && panel.value) void loadManifest() })

// ── What it is
const facts = computed(() => {
  const entry = plugin.value
  if (!entry) return []
  return [
    { label: t('plugins.id'), value: entry.id, code: true },
    { label: t('plugins.pluginType'), value: t(entry.type === 'adapter' ? 'plugins.typeAdapter' : 'plugins.pluginTypeNormal') },
    { label: t('plugins.version'), value: entry.version || t('common.nA'), code: true },
    { label: t('plugins.sdkVersion'), value: entry.sdk_version || t('common.nA'), code: true },
    { label: t('market.filterLabels.author'), value: entry.author?.name || entry.author?.email || t('common.noData') },
  ]
})

const dataOpen = ref(false)
const dataEverOpened = ref(false)
watch(dataOpen, (open) => { if (open) dataEverOpened.value = true })

onMounted(() => {
  void load()
  if (!pluginStore.pluginSummarySnapshotLoaded) {
    void pluginStore.fetchPluginSummaries().catch((error) => console.warn('[diagnose] the plugins could not be read', error))
  }
})
</script>

<style scoped>
.diagnose { display: flex; flex-direction: column; flex: 1 0 auto; width: 100%; max-width: var(--console-stage-w); min-width: 0; margin-inline: auto; padding: var(--nk-s-6) var(--console-gutter) var(--nk-s-8); box-sizing: border-box; }
.diagnose > .back-link { align-self: flex-start; }
.diagnose__head { display: flex; align-items: center; flex-wrap: wrap; gap: var(--nk-s-3) var(--nk-s-4); min-height: 48px; margin: var(--nk-s-2) 0 var(--nk-s-4); }
.diagnose__title { margin: 0; color: var(--nk-ink); font: var(--nk-fw-thin) var(--nk-fs-2xl) / 1.2 var(--nk-font-display); letter-spacing: calc(var(--nk-ls, 1) * .16em); white-space: nowrap; }
.diagnose__pick { width: 220px; flex: 0 1 auto; }
.diagnose__actions { display: flex; align-items: center; flex-wrap: wrap; gap: var(--nk-s-3) var(--nk-s-4); margin-inline-start: auto; }
.diagnose__link { color: var(--nk-primary-ink); font: var(--nk-type-hint); font-weight: 500; letter-spacing: var(--nk-type-hint-track); text-decoration: underline; text-decoration-color: color-mix(in srgb, var(--nk-primary-ink) 35%, transparent); text-underline-offset: 4px; }
.diagnose__link:hover { text-decoration-color: currentColor; }
.diagnose__missing { margin: 0 0 var(--nk-s-4); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.diagnose__loading { padding: var(--nk-s-8) 0; text-align: center; color: var(--nk-ink-2); }
.diagnose__body { position: relative; display: flex; flex-direction: column; flex: 1 0 auto; min-width: 0; padding-top: var(--nk-s-5); }
.diagnose__section { display: flex; flex-direction: column; flex: 1 0 auto; min-width: 0; }
.diagnose__paper { padding: var(--nk-s-6) var(--nk-s-8); min-width: 0; }
/* The log takes what the window leaves and scrolls on its own: out of the flow, or its lines would
   make the page as long as they are. */
.diagnose__paper--log { position: relative; flex: 1 0 auto; min-height: 360px; padding: 0; overflow: clip; }
.diagnose__paper--log > .log-viewer { position: absolute; inset: 0; }
.diagnose__muted { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.diagnose__facts { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 14px var(--nk-s-6); margin: 0 0 var(--nk-s-6); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.diagnose__facts dt { color: var(--nk-ink-3); }
.diagnose__facts dd { margin: 0; min-width: 0; color: var(--nk-ink); overflow-wrap: anywhere; -webkit-user-select: text; user-select: text; }
.diagnose__facts dd.is-code { font-family: var(--nk-font-mono); letter-spacing: 0; }
.diagnose__paper > .entry-list { padding: 0; }
@media (max-width: 860px) {
  .diagnose__paper { padding: var(--nk-s-5) var(--nk-s-4); }
  .diagnose__paper--log { padding: 0; }
}
@media (max-width: 640px) {
  .diagnose__actions { margin-inline-start: 0; }
}
</style>
