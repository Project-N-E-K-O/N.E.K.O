<template>
  <div class="agency" :class="{ 'agency--strip': strip, 'is-dragging': dragging }" :style="{ '--rail-w': `${strip ? STRIP : width}px` }" data-nk-hover-tab>
    <SessionRail ref="rail" :current="current" :strip="strip" :elsewhere="route.name === 'AgencyElsewhere'" :at-usage="route.name === 'AgencyUsage'" @elsewhere="router.push({ name: 'AgencyElsewhere' })" @usage="router.push({ name: 'AgencyUsage' })" @home="router.push({ name: 'Agency' })" @open="open" @summon="summon" @console="toConsole()" />
    <!-- The edge between the two can be moved. -->
    <div
      v-if="!strip" class="agency__edge" role="separator" aria-orientation="vertical" tabindex="0" :aria-label="t('shell.resize')"
      :aria-valuenow="width" :aria-valuemin="NARROWEST" :aria-valuemax="WIDEST"
      @pointerdown="grab" @keydown.left.prevent="setWidth(width - 12)" @keydown.right.prevent="setWidth(width + 12)" @dblclick="setWidth(USUAL)"
    />
    <i class="agency__star nk-star" aria-hidden="true" />
    <main class="agency__main">
      <SessionHead :row="current ? row : null" @menu="fromHead" />
      <p v-if="lost" class="agency__lost" role="status" data-testid="agency-lost">{{ t('shell.lost') }}</p>
      <p v-else-if="unpinned" class="agency__lost" role="status" data-testid="agency-unpinned">{{ describe(unpinned) }}</p>
      <!-- One screen gives way to another by its opacity alone, the old one gone before the new one comes. -->
      <router-view v-slot="{ Component, route: shown }">
        <Transition name="agency-swap" mode="out-in">
          <component :is="Component" :key="`${shown.fullPath} ${anew}`" class="agency__screen" v-on="shown.name === 'Agency' ? { summon, open } : shown.name === 'AgencyUsage' || shown.name === 'AgencyElsewhere' ? { open } : {}" />
        </Transition>
      </router-view>
    </main>
    <PartnerDrawer v-if="partnersAsked && row" v-model="partners" :key="row.id" :session="row.id" :name="row.name" />
  </div>
</template>

<script setup lang="ts">
import 'virtual:neko-ui-agency.css'
import './prose.css'
import './summon/catalog'
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, watch, watchEffect } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { rememberAsks } from '@/components/power/ask'
import { waitForPendingPaletteBoot } from '@/composables/useDarkMode'
import { standAsAgency } from '@/utils/openAgency'
import { front } from '@/utils/windowFront'
import SessionHead from './components/SessionHead.vue'
import SessionRail from './components/SessionRail.vue'
import { carryOn } from './handOver'
import type { FoundPlace, SessionRow } from './journal/types'
import { sessionOf, useOutsideStore } from './outside/store'
import { betweenOf } from './journal/journal'
import { useRefusals } from './refusals'
import { useNotice, useNoticeChoice } from './sessions/notice'
import { useAgencyStore } from './store'
import { useForAWhile } from './useForAWhile'
import { provideWords } from './words'

/**
 * The agency's window: the familiars on the left, one's conversation (or the colony) beside them.
 * A window of its own, `neko_agency`, apart from the console, whose layout it does not share.
 */
const words = provideWords()
const { t } = words
const { t: tt } = useI18n()
const store = useAgencyStore()
const route = useRoute()
const router = useRouter()
rememberAsks()

const current = computed(() => (route.name === 'AgencySession' ? String(route.params.session) : null))
const others = useOutsideStore()
const row = computed(() => {
  if (!current.value) return null
  const theirs = others.rowOf(current.value)
  return store.rowOf(current.value) ?? (theirs ? sessionOf(theirs, t('outside.untitled')) : null)
})
watchEffect(() => { document.title = `${row.value?.name ?? t(route.name === 'AgencyUsage' ? 'board.usage.title' : route.name === 'AgencyElsewhere' ? 'outside.title' : 'title')} - ${tt('app.titleSuffix')}` })

/** `place`: something that was looked for and found in it. */
function open(session: string, place?: FoundPlace) {
  store.wanted = place ? { session, turn: place.turn ?? betweenOf(place.entry), entry: place.entry, found: { commission: place.commission, cursor: place.cursor } } : null
  void router.push({ name: 'AgencySession', params: { session } })
}
useNotice(() => store.rows.values(), () => (store.loaded && !store.failure ? store.asOf() : null), words, open)
const { on: told, turn: tellMe } = useNoticeChoice()
/** As large as the main page opens it (`buildPluginDashboardWindowFeatures` of static/common-ui-hud.js), in the middle of the screen this window is on. */
function consoleFeatures(): string {
  const { width: across, height: down, availWidth, availHeight, availLeft = 0, availTop = 0 } = window.screen as Screen & { availLeft?: number; availTop?: number }
  const width = Math.min(1280, Math.round(across * 0.8))
  const height = Math.min(900, Math.round(down * 0.8))
  return `popup,width=${width},height=${height},left=${availLeft + Math.floor((availWidth - width) / 2)},top=${availTop + Math.floor((availHeight - height) / 2)}`
}
/** The console has a window of its own as well: this one stays where it is. */
function toConsole(of?: SessionRow | null) {
  // (One of another program is a member of no project: there it is among those that belong to none.)
  const to = of ? { path: '/familiars/space', query: { project: of.outside ? undefined : of.project ?? undefined, familiar: of.id } } : { path: '/' }
  const console_ = window.open(router.resolve(to).href, 'neko_plugin_dashboard', consoleFeatures())
  if (console_) front(console_)
}
const PartnerDrawer = defineAsyncComponent(() => import('./partners/PartnerDrawer.vue'))
const partnersAsked = ref(false)
const partners = ref(false)
watch(current, (session) => {
  // It was opened for the one before.
  partners.value = false
  store.show(session)
}, { immediate: true, flush: 'sync' })
const describe = useRefusals()
const { said: unpinned, say: refused, hush } = useForAWhile<unknown>()
watch(current, hush)
function fromHead(what: string) {
  hush()
  if (what === 'pin' && row.value) {
    const { id, pinned_at } = row.value
    // Said where it was asked for: they may be at another one by then.
    return void store.pin(id, !pinned_at).catch((reason) => { if (current.value === id) refused(reason) })
  }
  if (what === 'notice') return void tellMe(!told.value)
  if (what !== 'partners') return toConsole(row.value)
  partnersAsked.value = true
  partners.value = true
}
const summon = () => void router.push({ name: 'AgencySummon' })

// Said only once it lasts: the first moments of a window have no connection yet.
const LOST_AFTER_MS = 6000
const lost = ref(false)
let losing: ReturnType<typeof setTimeout> | null = null
watch(() => store.loaded && !store.live, (off) => {
  if (losing) clearTimeout(losing)
  losing = null
  if (off) losing = setTimeout(() => { lost.value = true }, LOST_AFTER_MS)
  else lost.value = false
}, { immediate: true })

// -- how wide the list is --------------------------------------------------------------------------
const USUAL = 300
const NARROWEST = 264
const WIDEST = 360
/** Below this width of the window only the heads are left of the list. */
const STRIP_BELOW = 1180
const STRIP = 64
const KEY = 'neko-agency-rail'
const width = ref(kept())
const strip = ref(window.innerWidth < STRIP_BELOW)
const dragging = ref(false)
function kept() {
  try {
    const value = Number(localStorage.getItem(KEY))
    return value >= NARROWEST && value <= WIDEST ? value : USUAL
  } catch {
    return USUAL
  }
}
function setWidth(value: number) {
  width.value = Math.min(WIDEST, Math.max(NARROWEST, Math.round(value)))
  try {
    localStorage.setItem(KEY, String(width.value))
  } catch {
    // Storage that is switched off: it holds until the window is closed.
  }
}
function grab(event: PointerEvent) {
  if (event.button !== 0) return
  const edge = event.currentTarget as HTMLElement
  const from = event.clientX - width.value
  dragging.value = true
  edge.setPointerCapture(event.pointerId)
  const move = (at: PointerEvent) => setWidth(at.clientX - from)
  const drop = () => {
    dragging.value = false
    edge.removeEventListener('pointermove', move)
    edge.removeEventListener('pointerup', drop)
    edge.removeEventListener('pointercancel', drop)
  }
  edge.addEventListener('pointermove', move)
  edge.addEventListener('pointerup', drop)
  edge.addEventListener('pointercancel', drop)
}
const fit = () => { strip.value = window.innerWidth < STRIP_BELOW }

const rail = ref<InstanceType<typeof SessionRail> | null>(null)
function onKey(event: KeyboardEvent) {
  if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) return
  const key = event.key.toLowerCase()
  if (key === 'k' && !strip.value) rail.value?.openFind()
  else if (key === 'n') summon()
  else return
  event.preventDefault()
}

/** How often the page that is shown was asked for again as its address has it. */
const anew = ref(0)
/** Sent to a page by another window (`openAgency`). */
function goTo(page: string) {
  const to = router.resolve(`/agency${page}`)
  // Which kind is chosen there is not in the address: the one that is named has it begin with that one again, whatever was chosen since.
  if (to.query.kind && to.fullPath === route.fullPath) anew.value += 1
  else void router.push(to)
}

const BOOT_SHELL = 'plugin-manager-boot-shell'
let stopWaiting: (() => void) | null = null
let stopStanding: (() => void) | null = null
onMounted(() => {
  void store.start()
  carryOn(store)
  window.addEventListener('resize', fit)
  window.addEventListener('keydown', onKey)
  stopStanding = standAsAgency(goTo)
  // The picture shown before the application was there (index.html) goes once this one stands.
  stopWaiting = waitForPendingPaletteBoot(() => document.getElementById(BOOT_SHELL)?.remove())
})
onBeforeUnmount(() => {
  stopWaiting?.()
  document.getElementById(BOOT_SHELL)?.remove()
  store.stop()
  if (losing) clearTimeout(losing)
  window.removeEventListener('resize', fit)
  window.removeEventListener('keydown', onKey)
  stopStanding?.()
})
</script>

<style scoped>
.agency {
  position: relative; display: grid; grid-template-columns: var(--rail-w) minmax(0, 1fr); grid-template-rows: minmax(0, 1fr); height: 100vh; overflow: hidden;
  background: var(--nk-glass-ice); color: var(--nk-ink); isolation: isolate;
}
/* The sky of the list runs out into the glass beside it: half gone at the edge, all of it 66px further on. */
.agency::before {
  content: ""; position: absolute; inset: 0 auto 0 0; width: calc(var(--rail-w) + 66px); z-index: -1; pointer-events: none;
  background: var(--nk-nav-veil), var(--nk-refract, none) left / 520% 100% no-repeat, var(--nk-glass-sky); background-blend-mode: normal, multiply, normal;
  mask: linear-gradient(90deg, #000 calc(100% - 132px), rgb(0 0 0 / .86) calc(100% - 108px), rgb(0 0 0 / .5) calc(100% - 66px), rgb(0 0 0 / .16) calc(100% - 26px), transparent);
}
/* Where the edge is, half way down: a divider on end, two short lines that fade out and a star. */
.agency::after {
  content: ""; position: absolute; left: var(--rail-w); top: 50%; width: 1px; height: 220px; translate: 0 -50%; pointer-events: none; background: var(--nk-line-strong);
  mask: linear-gradient(180deg, transparent, #000 calc(50% - 14px), transparent calc(50% - 14px) calc(50% + 14px), #000 calc(50% + 14px), transparent);
}
.agency__star { position: absolute; left: calc(var(--rail-w) + .5px); top: 50%; width: 13px; height: 13px; translate: -50% -50%; pointer-events: none; color: var(--nk-primary); }
.agency__main { position: relative; display: grid; grid-template-rows: 56px minmax(0, 1fr); grid-template-columns: minmax(0, 1fr); min-width: 0; min-height: 0; isolation: isolate; }
/* The light that comes through the glass, as on the console's own pages. It fades in where the sky runs out. */
.agency__main::before { content: ""; position: absolute; inset: 0; z-index: -1; pointer-events: none; background: var(--nk-refract, none) center / cover no-repeat; mix-blend-mode: multiply; opacity: var(--nk-refract-opacity, 0); mask: linear-gradient(90deg, transparent, rgb(0 0 0 / .5) 44px, #000 110px); }
.agency__screen { grid-row: 2; min-width: 0; min-height: 0; }
.agency__edge { position: absolute; left: calc(var(--rail-w) - 4px); top: 56px; bottom: 0; z-index: 5; width: 8px; cursor: col-resize; touch-action: none; outline: none; }
.agency__edge::after { content: ""; position: absolute; inset: 0 3px; border-radius: 2px; background: var(--nk-line-strong); opacity: 0; transition: opacity var(--nk-t-base) var(--nk-ease); }
.agency__edge:is(:hover, :focus-visible)::after, .is-dragging .agency__edge::after { opacity: .5; }
.is-dragging { cursor: col-resize; user-select: none; }
.agency__lost { position: absolute; left: 50%; top: 58px; z-index: 6; translate: -50% 0; margin: 0; padding: 4px 14px; border-radius: var(--nk-r-row); background: var(--nk-surface-solid); box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-shadow-1); color: var(--nk-warn); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap; }
.agency-swap-leave-active { transition: opacity calc(var(--nk-t-base) * .28) var(--console-ease-exit); }
/* Two or three frames of nothing in between: the two are never seen one over the other. */
.agency-swap-enter-active { transition: opacity calc(var(--nk-t-base) * .5) var(--console-ease-enter) 34ms; }
.agency-swap-enter-from, .agency-swap-leave-to { opacity: 0; }
@media (prefers-reduced-motion: reduce) { .agency-swap-enter-active, .agency-swap-leave-active, .agency__edge::after { transition: none; } }
</style>
