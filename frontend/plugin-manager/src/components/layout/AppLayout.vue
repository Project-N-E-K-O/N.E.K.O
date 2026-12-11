<template>
  <div
    class="app-root"
    :class="{
      'app-root--sidebar-collapsed': sidebarCollapsed,
      'app-root--focused': workspaceFocused,
    }"
  >
    <component :is="displayDialogComponent" v-if="displayDialogComponent" />
    <header class="window-titlebar nk-titlebar nk-streak-enter">
      <div class="titlebar-left">
        <span class="nk-star nk-star--mark nk-star--idle titlebar-star" aria-hidden="true"></span>
        <span class="titlebar-text nk-capbox" :title="t('app.brand')">{{ t('app.brand') }}</span>
      </div>
      <div class="titlebar-actions">
        <!-- The switch for all of NekoPower: in the titlebar, so it can be put off from every page. -->
        <TitlebarPower />
        <Header />
        <div class="titlebar-controls">
          <button
            v-if="pinAvailable"
            class="titlebar-control titlebar-control--pin"
            :class="['nk-winbtn', { 'is-pinned': isPinned }]"
            type="button"
            :title="pinLabel"
            :aria-label="pinLabel"
            :aria-pressed="isPinned"
            :disabled="pinPending"
            @click="togglePin"
          >
            <svg class="titlebar-pin-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">
              <path d="M8 3h8l-1 6 3 4H6l3-4-1-6Z"/>
              <path d="M12 13v8"/>
            </svg>
          </button>
          <button
            class="titlebar-control nk-winbtn"
            type="button"
            :title="t('common.minimize')"
            :aria-label="t('common.minimize')"
            @click="minimizeWindow"
          >
            <span class="titlebar-minimize-icon" aria-hidden="true"></span>
          </button>
          <button
            class="titlebar-control nk-winbtn"
            type="button"
            :title="maximizeLabel"
            :aria-label="maximizeLabel"
            @click="toggleMaximize"
          >
            <span class="titlebar-maximize-icon" :class="{ 'is-restored': isMaximized }" aria-hidden="true"></span>
          </button>
          <button
            class="titlebar-control titlebar-control--close nk-winbtn nk-winbtn--close"
            type="button"
            :title="t('common.close')"
            :aria-label="t('common.close')"
            @click="closeWindow"
          >
            <svg class="titlebar-close-icon" viewBox="0 0 12 12" fill="none" aria-hidden="true" focusable="false">
              <path d="M1.5 1.5L10.5 10.5M10.5 1.5L1.5 10.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
            </svg>
          </button>
        </div>
      </div>
    </header>

    <div class="app-shell" :class="{ 'app-shell--focused': workspaceFocused }">
      <aside
        v-show="!workspaceFocused"
        class="app-sidebar"
        :class="{ 'app-sidebar--collapsed': sidebarCollapsed }"
      >
        <Sidebar @collapse-change="sidebarCollapsed = $event" />
      </aside>

      <div class="app-body">
        <div v-if="connectionStore.disconnected" class="connection-banner" role="alert">
          <div class="connection-banner__inner nk-accent-card nk-accent-card--danger">
            {{ t('common.disconnected') }}
          </div>
        </div>

        <!-- A disk that is nearly full. Loaded once NekoPower is on, which is when it has something to say. -->
        <DiskSpaceNotice v-if="diskNoticeWanted" />

        <!-- The list of updates, a drawer: loaded the first time it is opened, then kept. -->
        <PluginUpdateDrawer v-if="updateDrawerLoaded" />

        <main class="app-main" data-yui-guide-id="plugin-main">
          <!-- One entry gives way to another as whole pages (PageSwap); its tabs swap under its head.
               Under the head the leaving tab's parent does not scroll: `@before-leave` notes where the main
               area and the tab stood, `@leave` (after the motion's own, which pins it) sends the main area back
               to the top, holding the leaving tab where it was seen (tabScroll.ts). -->
          <router-view v-slot="{ Component, route: currentRoute }">
            <PageSwap>
              <ConsolePage :key="pageKeyOf(currentRoute)" :route="currentRoute">
                <MotionTransition preset="page" :side="tabSide" @before-leave="rememberFrame" @leave="backToTopKeepingFrame">
                  <component :is="Component" :key="currentRoute.path" />
                </MotionTransition>
              </ConsolePage>
            </PageSwap>
          </router-view>
        </main>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, shallowRef, watch, type Component, type ShallowRef, type WatchStopHandle } from 'vue'
import MotionTransition from '@/motion/MotionTransition.vue'
import Sidebar from './Sidebar.vue'
import Header from './Header.vue'
import TitlebarPower from './TitlebarPower.vue'
import ConsolePage from './ConsolePage.vue'
import PageSwap from './PageSwap.vue'
import { pageKeyOf, placeOf, sectionById } from './consoleNav'
import { pendingPluginUpdates } from './pluginUpdateSignal'
import { backToTopKeepingFrame, rememberFrame } from './tabScroll'
import { useReconnectRefresh } from '@/composables/useReconnectRefresh'
import { usePluginDisplayDialog } from '@/composables/usePluginDisplayDialog'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import { useConnectionStore } from '@/stores/connection'
import { waitForPendingPaletteBoot } from '@/composables/useDarkMode'
import { useWorkspaceFocus } from '@/composables/useWorkspaceFocus'
import { powerEnabled } from '@/composables/usePowerState'
import { retryableModule } from '@/utils/retryableModule'
import { ElMessage } from 'element-plus'

const { t } = useI18n()
const connectionStore = useConnectionStore()

// Which way one tab's page gives way to another under its entry's head: the new page comes in
// from the side its tab is on (the head and the row of tabs stay; the line under the tabs slides).
const route = useRoute()
const tabSide = ref(0)
let lastPlace = placeOf(route)
watch(() => placeOf(route), (place) => {
  const before = lastPlace
  lastPlace = place
  if (!place.section || place.section !== before.section || !place.tab || !before.tab) return
  const tabs = sectionById(place.section).tabs
  tabSide.value = Math.sign(tabs.findIndex((tab) => tab.id === place.tab) - tabs.findIndex((tab) => tab.id === before.tab))
}, { flush: 'sync' })
useReconnectRefresh()
const { focused: workspaceFocused } = useWorkspaceFocus()
const sidebarCollapsed = ref(false)

const loadPluginDisplayDialog = retryableModule(
  () => import('@/components/plugin/PluginDisplayDialog.vue'),
)
const { confirmation: displayConfirmation, captureLoadFailure } = usePluginDisplayDialog()
const displayDialogComponent: ShallowRef<Component | null> = shallowRef(null)
// Retain a loaded dialog, but release the request if its optional chunk fails.
watch(displayConfirmation, (confirmation) => {
  if (!confirmation || displayDialogComponent.value) return
  const failRequest = captureLoadFailure()
  void loadPluginDisplayDialog().then(
    (module) => { displayDialogComponent.value = module.default },
    (error) => {
      if (failRequest?.(error instanceof Error ? error.message : String(error)))
        ElMessage.error(t('plugins.ui.loadError'))
    },
  )
}, { immediate: true })

// The update check, its list and the install-progress UI stay off the
// cold-start path (payload-budget e2e): the store is imported when the boot
// check fires, and the list is fetched the first time it opens, then kept
// mounted so its close-time cleanup still runs on every later close. The check
// opens nothing: what it finds shows as a dot on the sidebar's plugins entry
// and a line on the Installed tab.
const PluginUpdateDrawer = defineAsyncComponent(
  () => import('@/components/plugin/PluginUpdateDrawer.vue'),
)
const updateDrawerLoaded = ref(false)
// Kept once loaded: it goes away by itself when NekoPower is switched off.
const DiskSpaceNotice = defineAsyncComponent(() => import('./DiskSpaceNotice.vue'))
const diskNoticeWanted = ref(false)
watch(powerEnabled, (enabled) => { if (enabled) diskNoticeWanted.value = true }, { immediate: true })
let stopUpdateCountWatch: WatchStopHandle | null = null
let stopUpdatePopupWatch: WatchStopHandle | null = null
let updateCheckTimer: ReturnType<typeof setTimeout> | null = null
let updateCheckDisposed = false

async function startUpdateCheck(): Promise<void> {
  const { usePluginUpdatesStore } = await import('@/stores/pluginUpdates')
  if (updateCheckDisposed) return
  const pluginUpdatesStore = usePluginUpdatesStore()
  // `immediate` also catches a list the Installed tab opened before this module finished loading.
  stopUpdatePopupWatch = watch(() => pluginUpdatesStore.popupOpen, (open) => {
    if (open) updateDrawerLoaded.value = true
  }, { immediate: true })
  stopUpdateCountWatch = watch(() => pluginUpdatesStore.candidates.length, (count) => {
    pendingPluginUpdates.value = count
  }, { immediate: true })
  await pluginUpdatesStore.checkOnBoot()
}
const PLUGIN_MANAGER_BOOT_SHELL_ID = 'plugin-manager-boot-shell'
/** Let the first paint and the initial plugin fetch win the bandwidth race. */
const UPDATE_CHECK_BOOT_DELAY_MS = 1200
const PIN_STATE_RETRY_DELAYS_MS = [50, 150, 350, 750]
const isMaximized = ref(false)
const pinAvailable = ref(false)
const isPinned = ref(false)
const pinPending = ref(false)
let pinRequestGeneration = 0
let pinRetryTimer: ReturnType<typeof setTimeout> | null = null
let pinDisposed = false
let stopBootPaletteWait: (() => void) | null = null
const getWindowControl = () => window.nekoWindowControl
const isStalePinGeneration = (generation: number) => pinDisposed || generation !== pinRequestGeneration
const pinLabel = computed(() => isPinned.value ? t('common.unpinWindow') : t('common.pinWindow'))
const maximizeLabel = computed(() => isMaximized.value ? t('common.restore') : t('common.maximize'))

async function refreshMaximizeState() {
  const api = getWindowControl()
  if (typeof api?.isMaximized !== 'function') return
  try { isMaximized.value = !!(await api.isMaximized()) } catch {}
}

function applyPinState(state: NekoWindowControlResult | null | undefined) {
  if (!state) { pinAvailable.value = isPinned.value = false; return }
  pinAvailable.value = !!state.available
  isPinned.value = !!state.pinned
}

function clearPinStateRetry() {
  if (pinRetryTimer === null) return
  clearTimeout(pinRetryTimer)
  pinRetryTimer = null
}

function schedulePinStateRetry(generation: number, retryIndex: number) {
  if (isStalePinGeneration(generation) || retryIndex >= PIN_STATE_RETRY_DELAYS_MS.length) return
  clearPinStateRetry()
  pinRetryTimer = setTimeout(() => {
    pinRetryTimer = null
    if (isStalePinGeneration(generation)) return
    void refreshPinState({ generation, retryIndex: retryIndex + 1 })
  }, PIN_STATE_RETRY_DELAYS_MS[retryIndex])
}

async function refreshPinState(retryContext?: { generation: number; retryIndex: number }) {
  if (pinPending.value) return
  const isRetry = !!(
    retryContext
    && retryContext.generation === pinRequestGeneration
    && Number.isInteger(retryContext.retryIndex)
  )
  if (!isRetry) clearPinStateRetry()
  const generation = isRetry ? retryContext.generation : ++pinRequestGeneration
  const retryIndex = isRetry ? retryContext.retryIndex : 0
  const api = getWindowControl()
  if (!api?.getPinState) {
    if (generation === pinRequestGeneration) applyPinState(null)
    schedulePinStateRetry(generation, retryIndex)
    return
  }
  try {
    const state = await api.getPinState()
    if (isStalePinGeneration(generation)) return
    applyPinState(state)
    if (!state?.available) schedulePinStateRetry(generation, retryIndex)
  } catch {
    if (isStalePinGeneration(generation)) return
    applyPinState(null)
    schedulePinStateRetry(generation, retryIndex)
  }
}

async function togglePin() {
  const api = getWindowControl()
  if (!api?.togglePin || pinPending.value) return
  clearPinStateRetry()
  pinPending.value = true
  const generation = ++pinRequestGeneration
  let refreshAfterFailure = false
  try {
    const state = await api.togglePin()
    if (generation === pinRequestGeneration) applyPinState(state)
  } catch {
    refreshAfterFailure = true
  } finally {
    if (generation === pinRequestGeneration) pinPending.value = false
  }
  if (refreshAfterFailure && generation === pinRequestGeneration) await refreshPinState()
}

async function minimizeWindow() {
  try {
    await getWindowControl()?.minimize?.()
  } catch {}
}

async function toggleMaximize() {
  const api = getWindowControl()
  if (!api?.maximize) return
  try {
    const result = await api.maximize()
    if (result?.ok && typeof result.isMaximized === 'boolean') {
      isMaximized.value = result.isMaximized
      return
    }
    await refreshMaximizeState()
  } catch {}
}

function handleWindowFocus() {
  void refreshPinState()
}

function closeWindow() {
  close()
}

const removeBootShell = () => document.getElementById(PLUGIN_MANAGER_BOOT_SHELL_ID)?.remove()
onMounted(() => {
  stopBootPaletteWait = waitForPendingPaletteBoot(removeBootShell)
  void refreshPinState()
  void refreshMaximizeState()
  addEventListener('resize', refreshMaximizeState)
  addEventListener('focus', handleWindowFocus)
  // Once per panel window; silent on failure and hidden when nothing is
  // outdated, so it can never block the panel from being used.
  updateCheckTimer = setTimeout(() => {
    updateCheckTimer = null
    startUpdateCheck().catch((err: unknown) => {
      console.warn('[plugin-updates] boot check could not start', err)
    })
  }, UPDATE_CHECK_BOOT_DELAY_MS)
})

onBeforeUnmount(() => {
  stopBootPaletteWait?.()
  stopBootPaletteWait = null
  removeBootShell()
  pinDisposed = true
  pinRequestGeneration += 1
  clearPinStateRetry()
  pinPending.value = false
  removeEventListener('resize', refreshMaximizeState)
  removeEventListener('focus', handleWindowFocus)
  updateCheckDisposed = true
  if (updateCheckTimer !== null) clearTimeout(updateCheckTimer)
  stopUpdatePopupWatch?.()
  stopUpdateCountWatch?.()
})
</script>

<style scoped>
.app-root { position: relative; height: 100vh; display: grid; grid-template-columns: auto minmax(0, 1fr); grid-template-rows: var(--header-height) minmax(0, 1fr); overflow: hidden; isolation: isolate; background: var(--nk-glass-ice); color: var(--nk-ink); }
.app-root::before { content: ""; position: relative; grid-column: 1; grid-row: 1 / -1; z-index: -1; pointer-events: none; background: var(--nk-nav-veil), var(--nk-refract, none) left / 520% 100% no-repeat, var(--nk-glass-sky); background-blend-mode: normal, multiply, normal; box-shadow: 1px 0 0 var(--nk-nav-edge); }
.app-root::after { content: ""; position: relative; grid-column: 2; grid-row: 1 / -1; z-index: -1; pointer-events: none; background: linear-gradient(90deg, var(--nk-nav-shade), transparent) left / 16px 100% no-repeat, var(--nk-refract, none) center / cover no-repeat; mix-blend-mode: multiply; opacity: var(--nk-refract-opacity, 0); --nk-breathe-lo: calc(var(--nk-refract-opacity, 0) * var(--nk-breathe-depth, .3)); --nk-breathe-hi: var(--nk-refract-opacity, 0); animation-name: var(--nk-glass-breathe, none); animation-duration: var(--nk-t-breathe, 4s); animation-timing-function: ease-in-out; animation-iteration-count: infinite; animation-direction: alternate-reverse; }
.app-root--focused { grid-template-columns: 0 minmax(0, 1fr); }
.app-root--focused::before { display: none; }
.app-root--focused::after { background: var(--nk-refract, none) center / cover no-repeat; }

.window-titlebar { position: relative; grid-column: 1 / -1; grid-row: 1; height: var(--header-height); padding: 0 12px 0 0; display: flex; justify-content: space-between; align-items: center; -webkit-app-region: drag; user-select: none; z-index: 20; }
.titlebar-left { display: flex; align-items: center; gap: 10px; min-width: 0; flex-shrink: 0; color: var(--nk-ink-sky); transition: width var(--nk-t-base) var(--nk-ease), padding var(--nk-t-base) var(--nk-ease); }
.app-root:not(.app-root--sidebar-collapsed, .app-root--focused) .titlebar-left { width: var(--sidebar-width); padding: 0 14px 0 22px; }
.app-root--sidebar-collapsed:not(.app-root--focused) .titlebar-left { width: var(--sidebar-collapsed-width); padding: 0; justify-content: center; }
.app-root--sidebar-collapsed:not(.app-root--focused) .titlebar-text { display: none; }
.app-root--focused .titlebar-left { width: auto; flex-shrink: 1; min-width: 0; padding: 0 12px 0 20px; color: var(--nk-ink); }
.app-root--focused .titlebar-star { color: var(--nk-icon); }
.titlebar-star { width: 20px; height: 20px; flex-shrink: 0; }
.titlebar-text { min-width: 0; font: var(--nk-fw-title-strong) calc(var(--nk-fs-lg) * 1.2) / 1 var(--nk-font-display); letter-spacing: calc(var(--nk-ls, 1) * .08em); color: inherit; overflow-x: clip; overflow-y: visible; text-overflow: ellipsis; white-space: nowrap; }
.titlebar-actions { display: flex; align-items: center; gap: 8px; flex-shrink: 0; -webkit-app-region: no-drag; }
.titlebar-controls { display: flex; align-items: center; gap: 6px; padding-left: 8px; position: relative; -webkit-app-region: no-drag; }
.titlebar-controls::before { content: ""; position: absolute; left: 0; top: 50%; width: 1px; height: 14px; transform: translateY(-50%); background: var(--nk-line); }
.titlebar-control { -webkit-app-region: no-drag; position: relative; }
.titlebar-control:disabled { opacity: .45; pointer-events: none; }
.titlebar-control--pin.is-pinned { background: var(--nk-primary-soft); color: var(--nk-primary-ink-base); }
.titlebar-control--pin.is-pinned:hover { background: var(--nk-tonal-hover-bg); color: var(--nk-primary-ink-base); }

@keyframes neko-plugin-pin-lock { 0% { transform: rotate(-40deg); } 100% { transform: rotate(0deg) translateY(-1px); } }
.titlebar-pin-icon { display: block; width: 16px; height: 16px; transform: rotate(-40deg); transform-origin: 50% 68%; transition: transform var(--nk-t-base) var(--nk-ease); }
.titlebar-control--pin.is-pinned .titlebar-pin-icon { transform: rotate(0deg) translateY(-1px); animation: neko-plugin-pin-lock var(--nk-t-base) var(--nk-ease); }
.titlebar-minimize-icon { width: 13px; height: 1.5px; border-radius: var(--nk-r-pill); background: currentColor; }
.titlebar-maximize-icon { position: relative; width: 12px; height: 12px; border: 1.5px solid currentColor; border-radius: 2.5px; }
.titlebar-maximize-icon.is-restored { width: 10px; height: 10px; transform: translate(1.5px, 1.5px); }
.titlebar-maximize-icon.is-restored::before { content: ""; position: absolute; left: -4.5px; top: -4.5px; width: 10px; height: 10px; border: 1.5px solid currentColor; border-radius: 2.5px; }
.titlebar-close-icon { width: 12px; height: 12px; }

.app-shell { display: contents; }
.app-sidebar { grid-column: 1; grid-row: 2; position: relative; z-index: 10; width: var(--sidebar-width); min-height: 0; transition: width var(--nk-t-base) var(--nk-ease); --nk-ink: var(--nk-ink-sky); --nk-ink-2: var(--nk-ink-sky-2); --nk-ink-3: var(--nk-ink-sky-2); --nk-primary-ink: var(--nk-icon); --nk-tonal-ink: var(--nk-ink-sky); }
.app-sidebar--collapsed { width: var(--sidebar-collapsed-width); }
.app-body { grid-column: 2; grid-row: 2; display: flex; flex-direction: column; min-width: 0; min-height: 0; overflow: hidden; }
/* Pages of all lengths come and go here. Its scrollbar is the library's floating one (main.ts loads
   virtual:neko-floatbar.js): it floats over the content padding and takes no width, so nothing
   shifts sideways when a page starts or stops scrolling, and no gutter is kept for it. */
.app-main { position: relative; flex: 1; min-height: 0; overflow-y: auto; }
.connection-banner { flex-shrink: 0; padding: var(--nk-s-2) var(--content-padding) 0; }
.connection-banner__inner { padding: 9px 14px; border-radius: var(--nk-r-ctl); color: var(--nk-danger); font: 500 var(--nk-fs-sm) / 1.4 var(--nk-font); }

/* The narrowest windows: the brand gives its place to NekoPower's switch and the window buttons. */
@media (max-width: 400px) {
  .app-root:not(.app-root--focused) .window-titlebar .titlebar-left { width: 0; padding: 0; overflow: hidden; }
}
@media (max-width: 640px) {
  .app-sidebar { width: var(--sidebar-collapsed-width); }
  .app-root:not(.app-root--focused) .titlebar-left { width: var(--sidebar-collapsed-width); padding: 0; justify-content: center; }
  .app-root:not(.app-root--focused) .titlebar-text { display: none; }
  .connection-banner { padding-inline: var(--nk-s-2); }
}
@media (prefers-reduced-motion: reduce) {
  .app-root::after, .titlebar-control--pin.is-pinned .titlebar-pin-icon { animation: none !important; }
  .app-sidebar, .titlebar-left, .titlebar-pin-icon { transition: none; }
}
</style>
