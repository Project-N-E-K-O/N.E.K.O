<template>
  <nav
    ref="sidebar"
    class="sidebar"
    :class="{ 'sidebar--collapsed': effectiveCollapsed }"
    :aria-label="t('app.brand')"
  >
    <!-- Middle seam tactile collapse/expand handle: hidden at rest, revealed when hovering the sidebar or focused -->
    <button
      v-if="!narrow"
      ref="sidebarToggle"
      class="sidebar-edge-toggle"
      type="button"
      :aria-label="t(effectiveCollapsed ? 'nav.expandSidebar' : 'nav.collapseSidebar')"
      :title="t(effectiveCollapsed ? 'nav.expandSidebar' : 'nav.collapseSidebar')"
      :aria-expanded="!effectiveCollapsed"
      aria-controls="sidebar-navigation"
      @click="toggleCollapsed"
    >
      <svg
        class="sidebar-edge-toggle__icon"
        :class="{ 'is-collapsed': effectiveCollapsed }"
        viewBox="0 0 14 14"
        fill="none"
        stroke="currentColor"
        stroke-width="1.8"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
        focusable="false"
      >
        <path d="M8.75 3.25L5 7l3.75 3.75" />
      </svg>
    </button>

    <div id="sidebar-navigation" class="sidebar-nav">
      <button
        v-for="section in MAIN"
        :key="section.id"
        type="button"
        class="nav-item"
        :class="{ 'nav-item--active nk-starcorner': current === section.id }"
        :aria-label="labelOf(section)"
        :title="effectiveCollapsed ? labelOf(section) : undefined"
        :aria-current="current === section.id ? 'page' : undefined"
        :data-section="section.id"
        :data-yui-guide-id="section.guideId || null"
        @click="open(section, $event)"
      >
        <NavIcon class="nav-item__icon" :name="section.icon" />
        <span class="nav-item__label">{{ t(section.label) }}</span>
        <!-- Updates wait: a small dot instead of a list popping up by itself. -->
        <span v-if="dotted(section)" class="nav-item__dot" data-testid="nav-updates-dot" aria-hidden="true" />
      </button>
    </div>

    <!-- The developer center: below the four, quieter than they are. -->
    <div class="sidebar-foot">
      <button
        type="button"
        class="nav-dev"
        :class="{ 'nav-dev--active': current === DEVELOPER.id }"
        :aria-label="t(DEVELOPER.label)"
        :title="effectiveCollapsed ? t(DEVELOPER.label) : undefined"
        :aria-current="current === DEVELOPER.id ? 'page' : undefined"
        :data-section="DEVELOPER.id"
        @click="open(DEVELOPER, $event)"
      >
        <NavIcon class="nav-dev__icon" :name="DEVELOPER.icon" />
        <span class="nav-dev__label">{{ t(DEVELOPER.label) }}</span>
      </button>
    </div>
  </nav>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { usePluginStore } from '@/stores/plugin'
import { nkFlash } from '@/motion/nkFlash'
import { useSidebarState } from '@/composables/useSidebarState'
import { sidebarGuideRevealActive } from '@/composables/useSidebarRuntimeState'
import NavIcon from './NavIcon.vue'
import { SECTIONS, placeOf, type ConsoleSection } from './consoleNav'
import { pendingPluginUpdates } from './pluginUpdateSignal'

const emit = defineEmits<{ 'collapse-change': [collapsed: boolean] }>()
const sidebar = ref<HTMLElement | null>(null)
const sidebarToggle = ref<HTMLButtonElement | null>(null)
const { collapsed, narrow, toggleCollapsed } = useSidebarState()
const route = useRoute()
const router = useRouter()
const { t } = useI18n()
const pluginStore = usePluginStore()

const MAIN = SECTIONS.filter((section) => section.id !== 'developer')
const DEVELOPER = SECTIONS.find((section) => section.id === 'developer')!

// The handle goes away in a narrow window: focus on it moves to the first entry instead of being lost.
watch(narrow, (value) => {
  if (value && document.activeElement === sidebarToggle.value) {
    sidebar.value?.querySelector<HTMLButtonElement>('.nav-item')?.focus()
  }
}, { flush: 'sync' })
// A guide pointing at the entries shows their names even where the user keeps the sidebar narrow.
const effectiveCollapsed = computed(() => narrow.value || (collapsed.value && !sidebarGuideRevealActive.value))
watch(effectiveCollapsed, (value) => {
  emit('collapse-change', value)
}, { immediate: true })

const current = computed(() => placeOf(route).section)
const dotted = (section: ConsoleSection) => section.id === 'plugins' && pendingPluginUpdates.value > 0
const labelOf = (section: ConsoleSection) => (
  dotted(section) ? `${t(section.label)} · ${t('console.pluginsHaveUpdates')}` : t(section.label)
)

let openSeq = 0
/**
 * To the entry's first tab. On one of its tabs already, nothing happens; from a page opened
 * inside it (a plugin's own page, a task), back to the entry.
 */
async function open(section: ConsoleSection, event: MouseEvent) {
  const place = placeOf(route)
  if (place.section === section.id && place.tab) return
  const target = event.currentTarget instanceof HTMLElement ? event.currentTarget : null
  const switching = place.section !== section.id
  const seq = ++openSeq
  try {
    const failure = await router.push(section.to)
    // Lit (总纲 3.4 / 3.5) only when the entry became the current one by this click, not by a later one.
    if (!failure && switching && target?.isConnected && seq === openSeq && placeOf(route).section === section.id) {
      nkFlash(target)
    }
  } catch {
    // A navigation that was turned down keeps the page where it is.
  }
}

onMounted(() => {
  // The developer center lists the adapters, and the plugins' head counts them: read once at start.
  if (pluginStore.pluginSummariesWithStatus.length === 0) {
    void pluginStore.fetchPluginSummaries().catch(error => {
      console.warn('Sidebar plugin refresh failed:', error)
    })
  }
})
</script>

<style scoped>
.sidebar { position: relative; min-height: 0; height: 100%; display: flex; flex-direction: column; padding: 0; }
.sidebar-nav { display: flex; flex-direction: column; gap: 10px; flex: 1; min-height: 0; overflow: hidden auto; padding: 22px 16px 12px; }

/* Middle seam tactile collapse/expand handle */
.sidebar-edge-toggle {
  position: absolute;
  top: 50%;
  right: -13px;
  z-index: 30;
  width: 20px;
  height: 48px;
  padding: 0;
  border-radius: var(--nk-r-pill);
  border: var(--nk-stroke) solid var(--nk-line-strong);
  background: linear-gradient(180deg, var(--nk-surface-solid), var(--nk-surface-2));
  color: var(--nk-primary-ink-base);
  box-shadow: var(--nk-shadow-1);
  display: grid;
  place-items: center;
  cursor: pointer;
  opacity: 0;
  transform: translateY(-50%) translateX(-3px) scale(0.94);
  transition:
    opacity var(--nk-t-fast) var(--nk-ease),
    transform var(--nk-t-fast) var(--nk-ease),
    border-color var(--nk-t-base),
    background-color var(--nk-t-base),
    box-shadow var(--nk-t-base),
    filter var(--nk-t-base);
}
.sidebar:hover .sidebar-edge-toggle,
.sidebar-edge-toggle:hover,
.sidebar-edge-toggle:focus-visible {
  opacity: 1;
  transform: translateY(-50%) translateX(0) scale(1);
}
.sidebar-edge-toggle:hover {
  border-color: var(--nk-primary);
  background: var(--nk-surface-solid);
  box-shadow: var(--nk-hover-ring), var(--nk-shadow-2);
  filter: var(--nk-hover);
}
.sidebar-edge-toggle:active { transform: translateY(-50%) scale(var(--nk-press-sm)); }
.sidebar-edge-toggle__icon { display: block; width: 14px; height: 14px; transition: transform var(--nk-t-base) var(--nk-ease); }
.sidebar-edge-toggle__icon.is-collapsed { transform: rotate(180deg); }

/* The four entries: large, the current one lit with its star corner. */
.nav-item {
  position: relative; display: flex; align-items: center; gap: 14px; flex: none; width: 100%; height: 48px;
  padding: 0 16px; border: var(--nk-stroke) solid transparent; border-radius: var(--nk-r-ctl);
  background: transparent; color: var(--nk-ink-sky-2); font: var(--nk-fw-text) var(--nk-fs-lg) / 1 var(--nk-font);
  letter-spacing: calc(var(--nk-ls, 1) * .2em); cursor: pointer; text-align: left; white-space: nowrap;
  transition: background-color var(--nk-t-base), color var(--nk-t-base), box-shadow var(--nk-t-fast), filter var(--nk-t-base), transform var(--nk-t-fast) var(--nk-ease);
}
.nav-item:hover { background: var(--nk-primary-soft); color: var(--nk-ink); box-shadow: var(--nk-hover-ring); }
.nav-item:active { transform: scale(var(--nk-press)); }
.nav-item--active {
  color: var(--nk-on-lit); background: var(--nk-lit) border-box; border-color: transparent;
  box-shadow: var(--nk-lit-shadow), var(--nk-lit-glow);
  --nk-starcorner-inset: var(--nk-stroke); --nk-starcorner-size: 10.5px; --nk-starcorner-color: var(--nk-star-corner);
}
.nav-item--active:hover { color: var(--nk-on-lit); background: var(--nk-lit) border-box; filter: var(--nk-hover); box-shadow: var(--nk-hover-ring), var(--nk-lit-shadow), var(--nk-lit-glow); }
.nav-item__icon { width: 22px; height: 22px; color: var(--nk-icon); transition: color var(--nk-t-base); }
.nav-item:not(.nav-item--active):hover .nav-item__icon { color: var(--nk-ink); }
.nav-item--active .nav-item__icon { color: var(--nk-on-lit); }
.nav-item__dot {
  flex: none; width: 8px; height: 8px; border-radius: 50%;
  background: var(--nk-primary); box-shadow: 0 0 0 3px var(--nk-primary-soft);
}
.nav-item--active .nav-item__dot { background: var(--nk-on-lit); box-shadow: none; }
.sidebar--collapsed .nav-item__dot { position: absolute; top: 9px; right: 9px; }
.nav-item__label { min-width: 0; flex: 1; line-height: 1.4; overflow-x: clip; overflow-y: visible; text-overflow: ellipsis; text-box: trim-both cap alphabetic; }

/* The developer center: a small, quieter way in at the foot of the sidebar. */
.sidebar-foot { flex: none; margin: 0 16px; padding: 12px 0 16px; border-top: 1px solid var(--nk-line); }
.nav-dev {
  display: flex; align-items: center; gap: 10px; width: 100%; height: 36px; padding: 0 16px;
  border: 0; border-radius: var(--nk-r-row); background: transparent; color: var(--nk-ink-3); opacity: .85;
  font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); cursor: pointer; text-align: left; white-space: nowrap;
  transition: background-color var(--nk-t-base), color var(--nk-t-base), opacity var(--nk-t-base), box-shadow var(--nk-t-fast);
}
.nav-dev:hover { opacity: 1; color: var(--nk-ink); background: var(--nk-primary-soft); box-shadow: var(--nk-hover-ring); }
.nav-dev--active { opacity: 1; color: var(--nk-ink); background: var(--nk-primary-soft); }
.nav-dev__icon { width: 16px; height: 16px; }
.nav-dev__label { min-width: 0; flex: 1; overflow-x: clip; overflow-y: visible; text-overflow: ellipsis; text-box: trim-both cap alphabetic; }

.sidebar--collapsed .sidebar-nav { padding: 22px 10px 12px; }
.sidebar--collapsed .sidebar-foot { margin: 0 10px; }
.sidebar--collapsed :is(.nav-item__label, .nav-dev__label) { display: none; }
.sidebar--collapsed :is(.nav-item, .nav-dev) { justify-content: center; padding-inline: 0; --nk-starcorner-size: 7px; }

@media (prefers-reduced-motion: reduce) {
  .nav-item, .nav-item__icon, .nav-dev,
  .sidebar-edge-toggle, .sidebar-edge-toggle__icon { transition: none; }
}
</style>
