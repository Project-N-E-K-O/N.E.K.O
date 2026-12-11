<template>
  <div class="plugin-detail" :class="{ 'plugin-detail--focus': focusActive }" :style="{ '--focus-top': focusTop }" data-yui-guide-id="plugin-detail-page">
    <div v-if="loading" class="plugin-detail__loading">
      <el-icon class="is-loading" :size="32"><Loading /></el-icon>
      <span>{{ t('common.loading') }}</span>
    </div>

    <template v-else-if="plugin">
      <!-- Once the head is scrolled out: the plugin's name and its switch stay on top. -->
      <div class="detail-strip" :class="{ 'is-shown': stripShown }" :inert="!stripShown" data-testid="detail-strip">
        <div class="detail-strip__bar">
          <div class="detail-strip__inner">
            <div class="detail-strip__row">
              <span class="detail-strip__name">{{ pluginDisplayText.name }}</span>
              <el-switch
                :model-value="used"
                :loading="switching"
                :disabled="switching || starting"
                :aria-label="w('installed.switchLabel', { name: pluginDisplayText.name })"
                data-testid="detail-strip-switch"
                @update:model-value="flip(!!$event)"
              />
            </div>
          </div>
        </div>
      </div>

      <!-- Focus mode: the panel has the whole window; this is the way out. -->
      <div v-if="focusActive" class="focus-bar" data-testid="focus-bar">
        <span class="focus-bar__title" :title="pluginDisplayText.name">{{ pluginDisplayText.name }}</span>
        <el-button
          size="small"
          :icon="ScaleToOriginal"
          :title="t('plugins.ui.exitFocusHint')"
          data-testid="focus-exit"
          @click="focusRequested = false"
        >{{ t('plugins.ui.exitFocus') }}</el-button>
      </div>

      <div class="plugin-detail__stage">
        <NavPage ref="navPage" :items="navItems" :label="d('nav')" :offset="STRIP_HEIGHT" :frozen="!isHere()">
          <template #before><BackLink to="/plugins" :label="t('nav.pluginsSection')" data-yui-guide-id="plugin-detail-back" /></template>
          <template #head>
            <header ref="head" class="detail-head" data-yui-guide-id="plugin-detail-header">
              <div class="detail-head__main">
                <h1 class="detail-head__name" data-yui-guide-id="plugin-detail-title">{{ pluginDisplayText.name }}</h1>
                <p class="detail-head__meta">
                  <template v-if="authorName">
                    <span :title="authorDisplay">{{ authorName }}</span>
                    <span class="detail-head__sep" aria-hidden="true">·</span>
                  </template>
                  <span>{{ t('plugins.version') }} <span class="detail-head__num">{{ plugin.version }}</span></span>
                  <span class="detail-head__sep" aria-hidden="true">·</span>
                  <StateDot :kind="state.kind" :text="state.text" data-testid="detail-state" />
                  <router-link v-if="state.kind === 'error'" class="detail-link" :to="diagnoseLocation(pluginId)" data-testid="detail-diagnose">
                    {{ w('installed.diagnose') }}
                  </router-link>
                  <span v-if="surfacesLoading" class="detail-head__loading" role="status" data-testid="surfaces-loading">
                    <el-icon class="is-loading" aria-hidden="true"><Loading /></el-icon>
                    <span>{{ t('plugins.ui.loading') }}</span>
                  </span>
                </p>
              </div>
              <div class="detail-head__end" data-yui-guide-id="plugin-detail-actions">
                <el-switch
                  :model-value="used"
                  :loading="switching"
                  :disabled="switching || starting"
                  :aria-label="w('installed.switchLabel', { name: pluginDisplayText.name })"
                  data-testid="plugin-detail-switch"
                  @update:model-value="flip(!!$event)"
                />
                <PluginDetailMenu
                  :plugin="plugin"
                  :name="pluginDisplayText.name"
                  :profile="profileNow"
                  :refreshing="refreshing"
                  @refresh="refreshAll"
                  @profiles="configEditor?.openProfiles()"
                  @open-panel="jumpTo('panel')"
                  :before-remove="async () => (await configEditor?.confirmDiscard()) ?? true"
                  @runtime-changed="refreshHostedSurfaceContexts()"
                  @removing="removing = $event"
                  @removed="configEditor?.release()"
                />
              </div>
            </header>
            <p v-if="update" class="detail-notice" data-testid="detail-update">
              <i class="detail-notice__dot" aria-hidden="true" />
              <span>{{ d('update.text', { version: update.latestVersion }) }}</span>
              <button type="button" class="detail-link" @click="updates.openFromButton()">{{ d('update.go') }}</button>
            </p>
            <p v-if="!surfacesLoading && surfaceLoadError" class="detail-notice detail-notice--warn" role="alert" data-testid="surfaces-error">
              <i class="detail-notice__dot" aria-hidden="true" />
              <span>{{ surfaceLoadError }}</span>
              <button type="button" class="detail-link" data-testid="surfaces-retry" @click="retrySurfaces">{{ t('market.retry') }}</button>
            </p>
          </template>

          <div class="nk-card detail-paper" data-yui-guide-id="plugin-detail-card">
            <section id="intro" class="detail-sec" :aria-labelledby="`${sectionId}-intro`">
              <h2 :id="`${sectionId}-intro`" class="detail-sec__title">{{ d('sections.intro') }}</h2>
              <p class="detail-intro">{{ pluginDisplayText.description || t('common.noData') }}</p>
              <PluginSource :plugin="plugin" />
            </section>

            <section v-if="displayedPanelSurfaces.length" id="panel" class="detail-sec" :aria-labelledby="`${sectionId}-panel`" data-yui-guide-id="plugin-detail-panel">
              <div class="detail-sec__head">
                <h2 :id="`${sectionId}-panel`" class="detail-sec__title">{{ t('plugins.ui.panel') }}</h2>
                <button type="button" class="detail-link detail-sec__aside" :title="t('plugins.ui.focusHint')" data-testid="focus-enter" @click="focusRequested = true">
                  <ConsoleIcon name="expand" class="detail-link__icon" />
                  <span>{{ d('panel.enlarge') }}</span>
                </button>
              </div>
              <SurfaceWarnings :warnings="surfaceWarnings" />
              <!-- Its place in the page stays while the panel itself fills the window. -->
              <div class="surface-slot">
                <div class="surface-slot__host" data-surface-slot="panel">
                  <SectionTabs
                    v-if="displayedPanelSurfaces.length > 1"
                    :model-value="activePanelSurfaceId"
                    :items="surfaceTabs(displayedPanelSurfaces)"
                    :label="t('plugins.ui.panel')"
                    :id-prefix="`${sectionId}-panels`"
                    @update:model-value="selectPanel"
                  />
                  <div
                    v-for="surface in displayedPanelSurfaces"
                    v-show="surface.id === activePanelSurfaceId"
                    :key="surface.id"
                    class="surface-slot__frame"
                  >
                    <HostedSurfaceFrame
                      :ref="(instance) => setPanelSurfaceFrameRef(surface.id, instance)"
                      :plugin-id="pluginId"
                      :surface="surface"
                      :active="isSurfaceActive(surface)"
                      :activation-revision="activationRevisionFor(surface)"
                      @open-logs="openLogs"
                      @message="relayHostedSurfaceMessageToStaticUi"
                    />
                  </div>
                </div>
              </div>
            </section>

            <section v-if="guideSurfaces.length" id="guide" class="detail-sec" :aria-labelledby="`${sectionId}-guide`" data-yui-guide-id="plugin-detail-guide">
              <h2 :id="`${sectionId}-guide`" class="detail-sec__title">{{ t('plugins.ui.guide') }}</h2>
              <SurfaceWarnings v-if="!displayedPanelSurfaces.length" :warnings="surfaceWarnings" />
              <div class="surface-slot surface-slot--guide">
                <div class="surface-slot__host" data-surface-slot="guide">
                  <SectionTabs
                    v-if="guideSurfaces.length > 1"
                    :model-value="activeGuideSurfaceId"
                    :items="surfaceTabs(guideSurfaces)"
                    :label="t('plugins.ui.guide')"
                    :id-prefix="`${sectionId}-guides`"
                    @update:model-value="selectGuide"
                  />
                  <div
                    v-for="surface in guideSurfaces"
                    v-show="surface.id === activeGuideSurfaceId"
                    :key="surface.id"
                    class="surface-slot__frame"
                  >
                    <HostedSurfaceFrame
                      :ref="(instance) => setGuideSurfaceFrameRef(surface.id, instance)"
                      :plugin-id="pluginId"
                      :surface="surface"
                      :active="isSurfaceActive(surface)"
                      :activation-revision="activationRevisionFor(surface)"
                      @open-logs="openLogs"
                      @message="relayHostedSurfaceMessageToStaticUi"
                    />
                  </div>
                </div>
              </div>
            </section>
            <SurfaceWarnings v-if="!displayedPanelSurfaces.length && !guideSurfaces.length && !surfaceLoadError" :warnings="surfaceWarnings" class="detail-sec" />

            <section id="settings" class="detail-sec" :aria-labelledby="`${sectionId}-settings`" data-yui-guide-id="plugin-detail-config">
              <PluginConfigEditor
                ref="configEditor"
                :plugin-id="pluginId"
                :bar-target="barTarget"
                @sections="configSections = $event"
                @profile="profileNow = $event"
              >
                <template #title><h2 :id="`${sectionId}-settings`" class="detail-sec__title">{{ d('sections.settings') }}</h2></template>
              </PluginConfigEditor>
            </section>

            <section id="permissions" class="detail-sec" :aria-labelledby="`${sectionId}-permissions`">
              <h2 :id="`${sectionId}-permissions`" class="detail-sec__title">{{ t('pluginConsent.title') }}</h2>
              <PluginPermissions ref="permissions" :key="pluginId" :plugin-id="pluginId" />
            </section>

            <section v-show="hasModels" id="models" class="detail-sec" :aria-labelledby="`${sectionId}-models`">
              <h2 :id="`${sectionId}-models`" class="detail-sec__title">{{ d('sections.models') }}</h2>
              <PluginModelBindings ref="bindings" :plugin-id="pluginId" @shown="hasModels = $event" />
            </section>

            <section id="diagnose" class="detail-sec" :aria-labelledby="`${sectionId}-diagnose`">
              <h2 :id="`${sectionId}-diagnose`" class="detail-sec__title">{{ d('sections.diagnose') }}</h2>
              <p class="detail-sec__lead">{{ d('diagnose.lead') }}</p>
              <ul class="detail-links">
                <li v-for="link in diagnoseLinks" :key="link.id">
                  <router-link class="detail-link" :to="link.to" :data-testid="`detail-diagnose-${link.id}`">{{ link.label }}</router-link>
                </li>
              </ul>
              <p class="detail-sec__note">{{ d('diagnose.where') }}</p>
            </section>
          </div>
          <!-- The bar for changed settings (PluginConfigEditor) sits at the bottom of the window while there are any. -->
          <div ref="barTarget" class="detail-savebar" />
        </NavPage>
      </div>
    </template>

    <ConsoleEmpty v-else :text="t('plugins.pluginNotFound')">
      <el-button @click="router.push('/plugins')">{{ d('notFoundBack') }}</el-button>
    </ConsoleEmpty>
  </div>
</template>

<script setup lang="ts">
/**
 * A plugin's own page, as one sheet: what it is, its panel and guide (the plugin's own pages,
 * embedded), its settings by group, its permissions, its models, and where to look when something
 * is wrong (the developer center's diagnosis page). Navigation inside the page on the left; the
 * name and the switch stay on top once the head is scrolled out.
 *
 * The page used to be tabs: `?tab=` still names a part of it, and the page opens there. What moved
 * to the diagnosis page is sent on by the router (components/plugin/detail/pluginRoutes.ts).
 */
import { ref, computed, nextTick, onMounted, onBeforeUnmount, provide, useId, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { useResizeObserver } from '@vueuse/core'
import { Loading, ScaleToOriginal } from '@element-plus/icons-vue'
import { usePluginStore } from '@/stores/plugin'
import { usePluginUpdatesStore } from '@/stores/pluginUpdates'
import BackLink from '@/components/console/BackLink.vue'
import ConsoleEmpty from '@/components/console/ConsoleEmpty.vue'
import ConsoleIcon from '@/components/console/ConsoleIcon.vue'
import NavPage, { type NavPageItem } from '@/components/console/NavPage.vue'
import SectionTabs from '@/components/console/SectionTabs.vue'
import StateDot from '@/components/console/StateDot.vue'
import HostedSurfaceFrame from '@/components/plugin/HostedSurfaceFrame.vue'
import PluginConfigEditor from '@/components/plugin/PluginConfigEditor.vue'
import PluginModelBindings from '@/components/plugin/PluginModelBindings.vue'
import PluginPermissions from '@/components/plugin/PluginPermissions.vue'
import { isStarting, pluginState } from '@/components/plugin/console/pluginState'
import { inUse, usePluginUseSwitch } from '@/components/plugin/console/usePluginUseSwitch'
import { usePluginConsoleWords } from '@/components/plugin/console/words'
import PluginDetailMenu from '@/components/plugin/detail/PluginDetailMenu.vue'
import PluginSource from '@/components/plugin/detail/PluginSource.vue'
import SurfaceWarnings from '@/components/plugin/detail/SurfaceWarnings.vue'
import { DIAGNOSE_TABS, diagnoseLocation, sectionOfTab } from '@/components/plugin/detail/pluginRoutes'
import { usePluginDetailWords } from '@/components/plugin/detail/words'
import { getPluginUiSurfaceInfo } from '@/api/plugins'
import { resolvePluginDisplayText, type PluginDisplayText } from '@/utils/pluginDisplay'
import type { PluginUiSurface, PluginUiWarning } from '@/types/api'
import {
  PLUGIN_DETAIL_REFRESH_HOSTED_PANELS_KEY,
  SINGLE_HOSTED_PANEL_REFRESH_PASS,
  refreshHostedPanelFrames,
} from '@/views/pluginDetailHostedPanelRefresh'
import { useWorkspaceFocusOwner } from '@/composables/useWorkspaceFocus'
import { providePluginDisplayPage } from '@/composables/usePluginDisplay'
import { usePluginDisplayDialog } from '@/composables/usePluginDisplayDialog'
import {
  pickPrimaryPanelSurface,
  renderablePanelSurfaces as selectRenderablePanelSurfaces,
} from '@/utils/pluginSurfaces'

/** Height of the strip at the top (the name and the switch): parts scrolled to rest below it. */
const STRIP_HEIGHT = 52

const route = useRoute()
const router = useRouter()
const pluginStore = usePluginStore()
const updates = usePluginUpdatesStore()
const useSwitch = usePluginUseSwitch()
const { t, locale } = useI18n()
const { w } = usePluginConsoleWords()
const { d } = usePluginDetailWords()
const sectionId = useId()

// One page per plugin (the address keys it). It stays mounted while it fades out, still showing its
// own plugin: by then the route is the next page's, and may well have an `id` of its own
// (logs/:id, adapter/:id/ui).
const pluginId = ref(typeof route.params.id === 'string' ? route.params.id : '')
const isHere = () => route.name === 'PluginDetail' && route.params.id === pluginId.value
const loading = ref(true)
const refreshing = ref(false)
const surfaces = ref<PluginUiSurface[]>([])
const surfaceWarnings = ref<PluginUiWarning[]>([])
const activePanelSurfaceId = ref('')
const activeGuideSurfaceId = ref('')
// A panel or a guide chosen by hand: reading the plugin's pages again does not take it back.
let userSurfaceIntent = false
function selectPanel(value: string) { userSurfaceIntent = true; activePanelSurfaceId.value = value }
function selectGuide(value: string) { userSurfaceIntent = true; activeGuideSurfaceId.value = value }
type SurfaceMessageReceiver = {
  sendSurfaceMessage: (data: unknown) => void
  refreshContext: () => Promise<void>
}
const panelSurfaceFrameRefs = new Map<string, SurfaceMessageReceiver>()
const guideSurfaceFrameRefs = new Map<string, SurfaceMessageReceiver>()

const navPage = ref<InstanceType<typeof NavPage> | null>(null)
const head = ref<HTMLElement | null>(null)
const barTarget = ref<HTMLElement | null>(null)
const configEditor = ref<InstanceType<typeof PluginConfigEditor> | null>(null)
const permissions = ref<InstanceType<typeof PluginPermissions> | null>(null)
const bindings = ref<InstanceType<typeof PluginModelBindings> | null>(null)
const configSections = ref<Array<{ name: string; label: string; target: string }>>([])
const profileNow = ref<string | null>(null)
const hasModels = ref(false)

let currentSurfaceLoadId = 0
let surfaceController: AbortController | null = null
let detailGeneration = 0
let detailMounted = false
const surfacesLoading = ref(false)
const surfaceLoadError = ref('')

/** Being removed: it stays on the page until the plugins' own page is there, rather than "not found". */
const removing = ref(false)
type ShownPlugin = ReturnType<typeof pluginStore.getPluginById>
const plugin = computed<ShownPlugin>((shown) => pluginStore.getPluginById(pluginId.value) ?? (removing.value ? shown ?? null : null))

const emptyPluginDisplayText: PluginDisplayText = { name: '', description: '', shortDescription: '' }
const pluginDisplayText = computed(() => {
  return plugin.value ? resolvePluginDisplayText(plugin.value, locale.value) : emptyPluginDisplayText
})
const authorDisplay = computed(() => {
  const author = plugin.value?.author
  if (!author) return ''
  if (author.name && author.email) return `${author.name} <${author.email}>`
  return author.name || author.email || ''
})
const authorName = computed(() => plugin.value?.author?.name || plugin.value?.author?.email || '')

// 面板的选取判据统一在 utils/pluginSurfaces.ts（适配器界面页用同一份，避免两侧分叉）。
// `auto` 在 manifest 里合法但还没有渲染器，留着它只会用占位块挡住可用的 legacy 静态 UI。
// Every renderable panel is kept, the host-generated static `main` compatibility one included:
// leaving it out would make that page unreachable.
const displayedPanelSurfaces = computed(() => selectRenderablePanelSurfaces(surfaces.value))
const guideSurfaces = computed(() => surfaces.value.filter((surface) => surface.kind === 'guide' || surface.kind === 'docs'))
// A generated static `main` is inserted before declared panels by the backend.
// Keep it accessible in the list, but select the first declared hosted panel when one exists.
const defaultPanelSurface = computed(() => pickPrimaryPanelSurface(surfaces.value))
const surfaceTabs = (list: readonly PluginUiSurface[]) => list.map((surface) => ({ id: surface.id, label: surface.title || surface.id }))

// ── The head: how it stands, the switch, an update waiting
const switchable = computed(() => (plugin.value ? { ...plugin.value, displayName: pluginDisplayText.value.name } : null))
const state = computed(() => pluginState(switchable.value ?? { id: '', name: '' }, w))
const used = computed(() => !!switchable.value && inUse(switchable.value))
const starting = computed(() => !!switchable.value && isStarting(switchable.value))
const switching = computed(() => useSwitch.isBusy(pluginId.value))
const update = computed(() => updates.candidates.find((candidate) => candidate.pluginId === pluginId.value) ?? null)

async function flip(on: boolean) {
  const target = switchable.value
  if (!target) return
  // Also when it did not work out: the plugin may have been stopped and started again on the way.
  // The panels are read again in the background: their refresh retries for a while on its own.
  await useSwitch.flip(target, on)
  void refreshHostedSurfaceContexts()
}

// The strip shows once the head left the top of the window.
const stripShown = ref(false)
let headWatch: IntersectionObserver | null = null
watch(head, (element) => {
  headWatch?.disconnect()
  headWatch = null
  stripShown.value = false
  if (!element || typeof IntersectionObserver !== 'function') return
  headWatch = new IntersectionObserver((entries) => {
    const last = entries[entries.length - 1]
    if (last) stripShown.value = !last.isIntersecting && last.boundingClientRect.top < (last.rootBounds?.top ?? 0)
  }, { root: element.closest('.app-main'), rootMargin: '-8px 0px 0px 0px' })
  headWatch.observe(element)
})

// ── Focus mode: the panel fills the window (the frame stays where it is, so nothing in it reloads)
const focusRequested = ref(false)
providePluginDisplayPage(focusRequested, () => pluginDisplayText.value.name || pluginId.value)
const { visible: displayDialogVisible } = usePluginDisplayDialog()
const focusActive = computed(() => focusRequested.value && displayedPanelSurfaces.value.length > 0)
useWorkspaceFocusOwner(focusActive)
/** Where the window's main area begins: lower while the "disconnected" banner is up. */
const focusTop = ref('var(--header-height)')
const mainArea = ref<HTMLElement | null>(null)
useResizeObserver(mainArea, () => { if (focusActive.value) measureFocus() })
function measureFocus() {
  const top = mainArea.value?.getBoundingClientRect().top
  if (top) focusTop.value = `${top}px`
}
watch(focusActive, (active) => { if (active) void nextTick(measureFocus) })
// Going to another page gives the window back at once, not only when this one has faded out.
watch(isHere, (here) => { if (!here) focusRequested.value = false })
// Iframe clients forward unhandled Esc through display.exit; this listener
// handles Esc while focus is on the host page.
function exitFocusOnEscape(event: KeyboardEvent) {
  if (event.key === 'Escape' && focusActive.value && !event.defaultPrevented && !displayDialogVisible.value) focusRequested.value = false
}

// ── Navigation inside the page
const navItems = computed<NavPageItem[]>(() => {
  const items: NavPageItem[] = [{ id: 'intro', label: d('sections.intro') }]
  if (displayedPanelSurfaces.value.length) items.push({ id: 'panel', label: t('plugins.ui.panel') })
  if (guideSurfaces.value.length) items.push({ id: 'guide', label: t('plugins.ui.guide') })
  items.push({
    id: 'settings',
    label: d('sections.settings'),
    subs: configSections.value.length > 1
      ? configSections.value.map((section) => ({ id: `settings:${section.name}`, label: section.label, target: section.target }))
      : [],
  })
  items.push({ id: 'permissions', label: t('pluginConsent.title') })
  if (hasModels.value) items.push({ id: 'models', label: d('sections.models') })
  items.push({ id: 'diagnose', label: d('sections.diagnose') })
  return items
})

const diagnoseLinks = computed(() => [
  ...DIAGNOSE_TABS.map((tab) => ({ id: tab as string, to: diagnoseLocation(pluginId.value, tab), label: d(`diagnose.tabs.${tab}`) })),
  { id: 'runs', to: '/runs', label: t('nav.runs') },
])

/** A part named by the address that is not on the page yet (a panel: the plugin's pages are still being read). */
let awaitedSection: string | null = null
function jumpTo(section: string, instant = false): boolean {
  return navPage.value?.jumpTo(section, { instant }) ?? false
}
async function followAddress(instant: boolean) {
  const section = sectionOfTab(route.query.tab)
  awaitedSection = null
  if (!section || (section === 'intro' && instant)) return
  await nextTick()
  if (!jumpTo(section, instant)) awaitedSection = section
}

function openLogs() {
  void router.push(diagnoseLocation(pluginId.value, 'logs'))
}

function syncSurfaceChoice(useRouteIntent = true) {
  const requestedSurfaceId = useRouteIntent && typeof route.query.surface === 'string' ? route.query.surface : ''
  const requestedTab = route.query.tab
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

const surfaceActivationRevisions = ref<Record<string, number>>({})
function surfaceActivationKey(surface: Pick<PluginUiSurface, 'kind' | 'id'>): string {
  return `${pluginId.value}:${surface.kind}:${surface.id}`
}

function activationRevisionFor(surface: Pick<PluginUiSurface, 'kind' | 'id'>): number {
  return surfaceActivationRevisions.value[surfaceActivationKey(surface)] ?? 0
}

function isSurfaceActive(surface: Pick<PluginUiSurface, 'kind' | 'id'>): boolean {
  return surface.kind === 'panel' ? activePanelSurfaceId.value === surface.id : activeGuideSurfaceId.value === surface.id
}

function isActivationRevision(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

function openHostedSurfaceFromStaticUi(payload: { pluginId?: string; surfaceId: string; kind?: string; activationRevision?: unknown }) {
  if (payload.pluginId && payload.pluginId !== pluginId.value) return
  let activeSurface: PluginUiSurface | undefined
  let activeSurfaceId = ''
  let section = 'panel'
  const preferPanel = payload.kind === 'panel'
  const preferGuide = payload.kind === 'guide' || payload.kind === 'docs'
  const panel = (preferPanel || !preferGuide)
    ? displayedPanelSurfaces.value.find((surface) => surface.id === payload.surfaceId)
    : undefined
  if (panel) {
    activePanelSurfaceId.value = panel.id
    activeSurface = panel
    activeSurfaceId = panel.id
  } else {
    const guide = (preferGuide || !preferPanel)
      ? guideSurfaces.value.find((surface) => surface.id === payload.surfaceId)
      : undefined
    if (!guide) return
    activeGuideSurfaceId.value = guide.id
    activeSurface = guide
    activeSurfaceId = guide.id
    section = 'guide'
  }
  if (isActivationRevision(payload.activationRevision)) {
    surfaceActivationRevisions.value[surfaceActivationKey(activeSurface)] = payload.activationRevision
  }
  router.replace({
    query: {
      ...route.query,
      tab: section,
      surface: activeSurfaceId,
    },
  })
  jumpTo(section)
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
  const isCurrent = () => detailMounted && loadId === currentSurfaceLoadId && requestLocale === locale.value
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
  syncSurfaceChoice(!userSurfaceIntent)
  if (awaitedSection) {
    await nextTick()
    // Not there because the pages could not be read: it is gone to once they are (the retry).
    if (jumpTo(awaitedSection, true) || !surfaceLoadError.value) awaitedSection = null
  }
  return true
}

async function retrySurfaces() {
  await fetchSurfaces()
}

/** Everything on the page, read again ("more" → refresh). Settings changed and not saved are asked about first. */
async function refreshAll() {
  const id = pluginId.value
  if (!id || refreshing.value) return
  refreshing.value = true
  try {
    if (configEditor.value && !(await configEditor.value.refresh())) return
    await Promise.all([
      pluginStore.fetchPluginDetail(id, true),
      pluginStore.fetchPluginStatus(id),
      fetchSurfaces(),
      permissions.value?.load(),
      bindings.value?.load(),
    ])
    void refreshHostedSurfaceContexts(SINGLE_HOSTED_PANEL_REFRESH_PASS)
  } catch (error) {
    console.warn(`Failed to refresh plugin ${id}:`, error)
  } finally {
    refreshing.value = false
  }
}

async function loadDetail() {
  const currentPluginId = pluginId.value
  const generation = ++detailGeneration
  const requestLocale = locale.value
  const isCurrent = () => detailMounted && generation === detailGeneration && requestLocale === locale.value
  loading.value = true
  try {
    await pluginStore.ensurePlugin(currentPluginId)
    if (!isCurrent()) return
    // Basic information and navigation do not wait for /surfaces or an optional
    // renderer. Requests below retain their existing API semantics.
    loading.value = false
    void pluginStore.fetchPluginStatus(currentPluginId)
    await Promise.all([followAddress(true), fetchSurfaces()])
  } catch (error) {
    // The template falls back to the not-found state once loading clears.
    if (isCurrent()) console.warn(`Failed to load plugin ${currentPluginId}:`, error)
  } finally {
    if (isCurrent()) loading.value = false
  }
}

onMounted(() => {
  detailMounted = true
  mainArea.value = document.querySelector<HTMLElement>('.app-main')
  window.addEventListener('keydown', exitFocusOnEscape)
  void loadDetail()
})
onBeforeUnmount(() => {
  detailMounted = false
  window.removeEventListener('keydown', exitFocusOnEscape)
  headWatch?.disconnect()
  surfaceController?.abort('detail-disposed')
  surfaceController = null
  detailGeneration += 1
  currentSurfaceLoadId += 1
  panelSurfaceFrameRefs.clear()
  guideSurfaceFrameRefs.clear()
})

watch(
  () => [route.query.tab, route.query.surface],
  () => {
    if (!isHere()) return
    userSurfaceIntent = false
    if (!surfacesLoading.value) syncSurfaceChoice()
    void followAddress(false)
  },
)

watch(
  locale,
  () => {
    if (!detailMounted || !isHere()) return
    surfaceController?.abort('detail-changed')
    surfaceController = null
    detailGeneration += 1
    currentSurfaceLoadId += 1
    // main.ts refreshes the cached detail. Toggling `loading` here, once the page shows, would
    // unmount the sheet and drop the settings' and the panel's drafts.
    if (loading.value) void loadDetail()
    else void fetchSurfaces()
  },
  { flush: 'sync' },
)
</script>

<style scoped>
/* One sheet under the plugin's name: the parts are told apart by space and a thin line, not boxes. */
.plugin-detail { position: relative; width: 100%; min-width: 0; }
.plugin-detail__stage { width: 100%; max-width: var(--console-stage-w); margin-inline: auto; padding: var(--nk-s-6) var(--console-gutter) var(--nk-s-10); box-sizing: border-box; }
.plugin-detail__loading { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: var(--nk-s-3); min-height: 240px; color: var(--nk-ink-2); }
.plugin-detail__loading .el-icon { color: var(--nk-primary-ink); }

.detail-head { display: flex; align-items: flex-start; gap: var(--nk-s-5); padding: 0 4px; margin-bottom: var(--nk-s-5); }
.detail-head__main { flex: 1; min-width: 0; }
.detail-head__name { margin: 0; color: var(--nk-ink); font: var(--nk-fw-thin) var(--nk-fs-2xl) / 1.2 var(--nk-font-display); letter-spacing: calc(var(--nk-ls, 1) * .16em); overflow-wrap: anywhere; }
.detail-head__name:lang(en) { letter-spacing: calc(var(--nk-ls, 1) * .05em); }
.detail-head__meta { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 8px; min-height: 24px; margin: 10px 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.detail-head__sep { color: var(--nk-ink-3); }
.detail-head__num { font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; letter-spacing: 0; }
/* Shown only when reading the plugin's pages takes a moment; it takes no place in the row. */
.detail-head__loading { display: inline-flex; align-items: center; gap: 6px; margin-inline-start: var(--nk-s-3); color: var(--nk-ink-3); animation: detail-late-in var(--nk-t-base) var(--nk-ease) 300ms both; }
@keyframes detail-late-in { from { opacity: 0; } to { opacity: 1; } }
.detail-head__end { display: flex; align-items: center; gap: var(--nk-s-4); flex: none; padding-top: 4px; }

.detail-notice { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px; margin: 0 4px var(--nk-s-5); color: var(--nk-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); overflow-wrap: anywhere; }
.detail-notice__dot { flex: none; width: 8px; height: 8px; border-radius: 50%; background: var(--nk-primary); }
.detail-notice--warn .detail-notice__dot { background: var(--nk-dot-warn); }

.detail-paper { padding: 0 var(--nk-s-10); }
.detail-sec { padding: var(--nk-s-8) 0 var(--nk-s-6); scroll-margin-top: 80px; }
.detail-sec + .detail-sec { border-top: 1px solid var(--nk-line); }
.detail-sec:last-child { padding-bottom: var(--nk-s-8); }
.detail-sec__head { display: flex; align-items: center; gap: var(--nk-s-4); min-height: 34px; }
.detail-sec__title { margin: 0; color: var(--nk-ink); font: var(--nk-type-page-title); letter-spacing: var(--nk-type-page-title-track); }
.detail-sec__aside { margin-inline-start: auto; }
.detail-sec__lead { margin: 6px 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.detail-sec__note { margin: var(--nk-s-3) 0 0; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.detail-intro { margin: var(--nk-s-3) 0 0; max-width: 38em; color: var(--nk-ink); font: var(--nk-fw-text) var(--nk-fs-md) / 1.85 var(--nk-font); letter-spacing: var(--nk-track); white-space: pre-line; overflow-wrap: anywhere; text-wrap: pretty; }

.detail-link {
  display: inline-flex; align-items: center; gap: 6px; padding: 0; border: 0; background: none; cursor: pointer;
  color: var(--nk-primary-ink); font: var(--nk-type-hint); font-weight: 500; letter-spacing: var(--nk-type-hint-track);
  text-decoration: underline; text-decoration-color: color-mix(in srgb, var(--nk-primary-ink) 35%, transparent); text-underline-offset: 4px;
}
.detail-link:hover { text-decoration-color: currentColor; }
.detail-link:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 3px; border-radius: 4px; }
.detail-link__icon { font-size: 16px; }
.detail-links { display: flex; flex-wrap: wrap; gap: 12px var(--nk-s-6); margin: var(--nk-s-4) 0 0; padding: 0; list-style: none; }

/* The plugin's own page: as tall as most of the window, so it can be used, and a strip of the sheet
   stays in sight above and below it to scroll the page by. */
.surface-slot { height: clamp(320px, calc(100vh - 320px), 640px); margin-top: var(--nk-s-4); }
.surface-slot--guide { height: clamp(280px, calc(100vh - 380px), 560px); }
.surface-slot__host { display: flex; flex-direction: column; height: 100%; min-height: 0; }
.surface-slot__frame { flex: 1 1 0; min-height: 0; display: flex; flex-direction: column; }
.surface-slot__host > .section-tabs { flex: none; margin-bottom: var(--nk-s-3); }

/* ── The strip that stays on top ── */
.detail-strip { position: sticky; top: 0; z-index: 5; height: 0; pointer-events: none; }
.detail-strip__bar {
  height: 52px; background: var(--nk-surface-solid); box-shadow: 0 .75px 0 var(--nk-card-edge), var(--nk-card-shadow);
  opacity: 0; translate: 0 -6px; visibility: hidden;
  transition: opacity var(--nk-t-base) var(--nk-ease), translate var(--nk-t-base) var(--nk-ease), visibility 0s linear var(--nk-t-base);
}
.detail-strip.is-shown .detail-strip__bar { opacity: 1; translate: 0 0; visibility: visible; pointer-events: auto; transition-delay: 0s; }
/* The name and the switch line up with the sheet below (NavPage's two columns). */
.detail-strip__inner { display: grid; grid-template-columns: 180px minmax(0, 760px); column-gap: var(--nk-s-10); height: 100%; max-width: var(--console-stage-w); margin-inline: auto; padding-inline: var(--console-gutter); box-sizing: border-box; }
.detail-strip__row { grid-column: 2; display: flex; align-items: center; gap: var(--nk-s-4); min-width: 0; padding-inline: var(--nk-s-10); }
.detail-strip__name { flex: 1; min-width: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); white-space: nowrap; overflow-x: clip; text-overflow: ellipsis; }
.detail-savebar { position: sticky; bottom: var(--nk-s-5); z-index: 3; }

/* ── Focus mode: the panel over everything, its place in the page kept. Only CSS changes: the frame
   is never moved in the document, which would reload what runs in it (a game would start over). ── */
.plugin-detail--focus [data-surface-slot='panel'] { position: fixed; inset: var(--focus-top) 0 0 0; height: auto; z-index: 15; background: var(--nk-surface-solid); }
.plugin-detail--focus [data-surface-slot='panel'] :deep(.hosted-surface-frame) { border: 0; border-radius: 0; }
.plugin-detail--focus [data-surface-slot='panel'] > .section-tabs { margin: 0; padding-inline: var(--nk-s-4); }
.plugin-detail--focus :is(.detail-strip, .detail-savebar) { display: none; }
/* What the panel covers cannot be reached with the keyboard either (its places stay, so nothing scrolls). */
.plugin-detail--focus .plugin-detail__stage { visibility: hidden; }
.plugin-detail--focus [data-surface-slot='panel'] { visibility: visible; }

.focus-bar {
  position: fixed; top: calc(var(--focus-top) + var(--nk-s-2)); left: 50%; transform: translateX(-50%); z-index: var(--nk-z-sheet);
  display: flex; align-items: center; gap: var(--nk-s-3); padding: 6px var(--nk-s-3) 6px var(--nk-s-4); border-radius: var(--nk-r-pill);
  background: var(--nk-surface-solid); border: var(--nk-stroke) solid var(--nk-line-strong); box-shadow: var(--nk-shadow-2);
  opacity: .35; transition: opacity var(--nk-t-base) var(--nk-ease);
}
.focus-bar:hover, .focus-bar:focus-within { opacity: 1; }
.focus-bar__title { font-size: var(--nk-fs-sm); font-weight: 500; color: var(--nk-ink); max-width: 360px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

@media (max-width: 1180px) {
  .detail-paper { padding: 0 var(--nk-s-8); }
  .detail-strip__inner { grid-template-columns: 160px minmax(0, 760px); column-gap: var(--nk-s-8); }
  .detail-strip__row { padding-inline: var(--nk-s-8); }
}
@media (max-width: 999px) {
  .detail-paper { padding: 0 var(--nk-s-6); }
  .detail-strip__inner { display: block; }
  .detail-strip__row { height: 100%; padding-inline: var(--nk-s-6); }
}
@media (max-width: 640px) {
  .detail-head { position: relative; flex-wrap: wrap; }
  /* A row of its own here would push the sheet down while it shows: it goes in the gap above the sheet. */
  .detail-head__loading { position: absolute; left: 4px; top: 100%; height: var(--nk-s-5); margin: 0; }
  .detail-paper { padding: 0 var(--nk-s-4); }
  .detail-strip__row { padding-inline: var(--nk-s-4); }
}
@media (prefers-reduced-motion: reduce) {
  .detail-strip__bar, .focus-bar { transition: none; }
  .detail-head__loading { animation: none; }
}
</style>
