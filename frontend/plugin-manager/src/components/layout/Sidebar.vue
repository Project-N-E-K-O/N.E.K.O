<template>
  <nav
    ref="sidebar"
    class="sidebar"
    :class="{ 'sidebar--collapsed': collapsed, 'sidebar--editing': editingLayout }"
  >
    <!-- Middle seam tactile collapse/expand handle: hidden at rest, revealed when hovering the sidebar or focused -->
    <button
      v-if="!narrow"
      ref="sidebarToggle"
      class="sidebar-edge-toggle"
      type="button"
      :aria-label="t(collapsed ? 'nav.expandSidebar' : 'nav.collapseSidebar')"
      :title="t(collapsed ? 'nav.expandSidebar' : 'nav.collapseSidebar')"
      :aria-expanded="!collapsed"
      aria-controls="sidebar-navigation"
      @click="toggleCollapsed"
    >
      <svg
        class="sidebar-edge-toggle__icon"
        :class="{ 'is-collapsed': collapsed }"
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

    <template v-if="!editingLayout">
      <div id="sidebar-navigation" class="sidebar-nav">
        <router-link
          v-for="item in visibleNavItems"
          :key="item.path"
          :to="item.path"
          custom
          v-slot="{ isExactActive, navigate }"
        >
          <button
            class="nav-item"
            :class="{
              'nav-item--active nk-starcorner': isExactActive || isRouteActive(item.path),
              'nav-item--sub': item.indented,
            }"
            :aria-label="item.label"
            :title="collapsed ? item.label : undefined"
            :aria-current="isExactActive || isRouteActive(item.path) ? 'page' : undefined"
            :data-yui-guide-id="item.guideId || null"
            @click="handleNavClick($event, item.path, isExactActive || isRouteActive(item.path), navigate)"
          >
            <el-icon class="nav-item__icon"><component :is="item.icon" /></el-icon>
            <span class="nav-item__label">{{ item.label }}</span>
          </button>
        </router-link>

        <!-- Adapters group -->
        <template v-if="adapters.length > 0">
          <div class="nav-divider" />
          <button
            ref="adapterToggle"
            class="nav-group-toggle"
            :class="{ 'nav-group-toggle--active': !adaptersExpanded && route.path.startsWith('/adapter/') }"
            type="button"
            :aria-label="t('nav.adapters')"
            :title="collapsed ? t('nav.adapters') : undefined"
            :aria-expanded="adaptersExpanded"
            aria-controls="sidebar-adapters"
            @click="toggleAdapters"
          >
            <span class="nav-group-label">{{ t('nav.adapters') }}</span>
            <el-icon class="nav-group-chevron" :class="{ 'is-open': adaptersExpanded }" aria-hidden="true"><ArrowDown /></el-icon>
          </button>
          <MotionTransition preset="quiet" mode="out-in">
            <div v-show="adaptersExpanded" id="sidebar-adapters" ref="adapterLinks" class="adapter-links" :inert="!adaptersExpanded" :aria-hidden="!adaptersExpanded">
              <!-- id 要编码：插件 id 不保证 URL 安全，`#` / `?` / `/` 会让下面这条路由匹配不上
                   或被拆成 hash/query，点进去就是空白页。-->
              <router-link
                v-for="adapter in adapters"
                :key="adapter.id"
                :to="`/adapter/${encodeURIComponent(adapter.id)}/ui`"
                custom
                v-slot="{ isActive, navigate }"
              >
                <button
                  class="nav-item nav-item--sub"
                  :class="{ 'nav-item--active nk-starcorner': isActive }"
                  :aria-label="adapter.name"
                  :title="collapsed ? adapter.name : undefined"
                  :aria-current="isActive ? 'page' : undefined"
                  @click="handleNavClick($event, `/adapter/${encodeURIComponent(adapter.id)}/ui`, isActive, navigate)"
                >
                  <el-icon class="nav-item__icon"><Link /></el-icon>
                  <span class="nav-item__label">{{ adapter.name }}</span>
                </button>
              </router-link>
            </div>
          </MotionTransition>
        </template>
      </div>

      <!-- Bottom layout customization entry -->
      <div class="sidebar-footer">
        <button
          type="button"
          class="sidebar-customize-btn"
          :class="{ 'sidebar-customize-btn--has-hidden': hiddenEntryCount > 0 }"
          :aria-label="customizeButtonLabel"
          :title="collapsed || hiddenEntryCount > 0 ? customizeButtonLabel : undefined"
          data-testid="sidebar-customize-toggle"
          @click="enterEditMode"
        >
          <span class="sidebar-customize-btn__icon-wrap">
            <svg class="sidebar-customize-btn__icon" viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">
              <rect x="2.5" y="2.5" width="5" height="5" rx="1.4" />
              <rect x="10.5" y="2.5" width="5" height="5" rx="1.4" />
              <rect x="2.5" y="10.5" width="5" height="5" rx="1.4" />
              <path d="M13 10.75v4.5M10.75 13h4.5" />
            </svg>
            <span v-if="collapsed && hiddenEntryCount > 0" class="sidebar-customize-btn__dot" aria-hidden="true" />
          </span>
          <span class="sidebar-customize-btn__label">{{ t('nav.customizeSidebar') }}</span>
          <span
            v-if="hiddenEntryCount > 0"
            class="sidebar-customize-btn__count"
            data-testid="sidebar-hidden-count"
            aria-hidden="true"
          >{{ hiddenEntryCount }}</span>
        </button>
      </div>
    </template>

    <!-- Lazy-loaded grouped layout editor: top-level drag/keyboard reorder, in-place child toggle & hidden module tray -->
    <SidebarLayoutEditor
      v-else
      :visible-groups="visibleGroups"
      :hidden-group-list="hiddenGroupList"
      :item-map="navItemByPath"
      :is-default="isDefault"
      @move-group="moveGroup"
      @move-group-by="moveVisibleGroupBy"
      @hide-group="hideGroup"
      @show-group="showGroup"
      @toggle-child="toggleChild"
      @reset="resetLayout"
      @done="editingLayout = false"
    />
  </nav>
</template>

<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, ref, watch } from 'vue'
import type { Component } from 'vue'
import { useRoute, type NavigationFailure } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { usePluginStore } from '@/stores/plugin'
import MotionTransition from '@/motion/MotionTransition.vue'
import { nkFlash } from '@/motion/nkFlash'
import { useSidebarState } from '@/composables/useSidebarState'
import { useSidebarLayout, type SidebarNavGroupDef } from '@/composables/useSidebarLayout'
import { Odometer, Box, VideoPlay, Monitor, Link, Collection, Connection, Tools, Setting, FolderOpened, HomeFilled, Lock, Tickets, ArrowDown } from '@element-plus/icons-vue'

const SidebarLayoutEditor = defineAsyncComponent(() => import('./SidebarLayoutEditor.vue'))

const emit = defineEmits<{ 'collapse-change': [collapsed: boolean] }>()
const sidebar = ref<HTMLElement | null>(null)
const sidebarToggle = ref<HTMLButtonElement | null>(null)
const { collapsed, narrow, toggleCollapsed } = useSidebarState()
const editingLayout = ref(false)

watch(narrow, (value) => {
  if (value) {
    editingLayout.value = false
    if (document.activeElement === sidebarToggle.value) {
      sidebar.value?.querySelector<HTMLButtonElement>('.nav-item')?.focus()
    }
  }
}, { flush: 'sync' })
watch(collapsed, (value) => {
  if (value) editingLayout.value = false
  emit('collapse-change', value)
}, { immediate: true })

const adaptersExpanded = ref(true)
const adapterToggle = ref<HTMLButtonElement | null>(null)
const adapterLinks = ref<HTMLElement | null>(null)
function toggleAdapters() {
  if (adaptersExpanded.value && adapterLinks.value?.contains(document.activeElement)) {
    adapterToggle.value?.focus()
  }
  adaptersExpanded.value = !adaptersExpanded.value
}

const route = useRoute()
const { t } = useI18n()
const pluginStore = usePluginStore()

const adapters = computed(() => pluginStore.pluginSummariesWithStatus.filter((p) => p.type === 'adapter'))

type NavItem = { path: string; icon: Component; label: string; guideId?: string; indented?: boolean }

const DEFAULT_NAV_GROUPS: readonly SidebarNavGroupDef[] = [
  { id: '/', children: [] },
  { id: '/familiars/space', children: ['/familiars/commissions'] },
  { id: '/familiars/runtime', children: ['/familiars/mcp'] },
  { id: '/plugins', children: ['/plugins/_overview', '/plugins/_privacy', '/plugins/_forge'] },
  { id: '/knowledge', children: [] },
  { id: '/model-api', children: [] },
  { id: '/runs', children: [] },
  { id: '/logs/_server', children: [] },
]

const {
  visibleGroups,
  hiddenGroupList,
  visibleFlatPaths,
  hiddenEntryCount,
  isDefault,
  hideGroup,
  showGroup,
  toggleChild,
  moveGroup,
  moveVisibleGroupBy,
  resetLayout,
} = useSidebarLayout(DEFAULT_NAV_GROUPS)

const navItems = computed<NavItem[]>(() => [
  { path: '/', icon: HomeFilled, label: t('power.nav.home') },
  { path: '/familiars/space', icon: FolderOpened, label: t('power.nav.space') },
  { path: '/familiars/commissions', icon: Tickets, label: t('power.nav.commissions'), indented: true },
  { path: '/familiars/runtime', icon: Setting, label: t('power.nav.runtime') },
  { path: '/familiars/mcp', icon: Link, label: t('power.nav.mcp'), indented: true },
  { path: '/plugins', icon: Box, label: t('nav.plugins'), guideId: 'sidebar-plugins' },
  { path: '/plugins/_overview', icon: Odometer, label: t('power.nav.overview'), guideId: 'sidebar-dashboard', indented: true },
  { path: '/plugins/_privacy', icon: Lock, label: t('nav.privacy'), indented: true },
  { path: '/plugins/_forge', icon: Tools, label: t('authoring.title'), indented: true },
  { path: '/knowledge', icon: Collection, label: t('nav.knowledge') },
  { path: '/model-api', icon: Connection, label: t('modelApi.title') },
  { path: '/runs', icon: VideoPlay, label: t('nav.runs'), guideId: 'sidebar-runs' },
  { path: '/logs/_server', icon: Monitor, label: t('nav.serverLogs'), guideId: 'sidebar-server-logs' },
])

const navItemByPath = computed(() => {
  const map = new Map<string, NavItem>()
  for (const item of navItems.value) map.set(item.path, item)
  return map
})

const visibleNavItems = computed(() =>
  visibleFlatPaths.value
    .map((path) => navItemByPath.value.get(path))
    .filter((item): item is NavItem => Boolean(item)),
)

const customizeButtonLabel = computed(() =>
  hiddenEntryCount.value > 0
    ? t('nav.customizeHiddenBadgeHint', { count: hiddenEntryCount.value })
    : t('nav.customizeSidebar'),
)

function enterEditMode() {
  if (collapsed.value && !narrow.value) toggleCollapsed()
  editingLayout.value = true
}

function isRouteActive(path: string): boolean {
  if (path === '/') return route.path === '/'
  // The plugins' own entry is not the current page while one of the entries below it is.
  // Only those: a plugin's own id may begin with an underscore.
  if (path === '/plugins') {
    const below = ['/plugins/_overview', '/plugins/_privacy', '/plugins/_forge'].some(own => route.path === own || route.path.startsWith(`${own}/`))
    return route.path === path || (route.path.startsWith('/plugins/') && !below)
  }
  return route.path === path || route.path.startsWith(`${path}/`)
}

let navClickSeq = 0
async function handleNavClick(
  event: MouseEvent,
  path: string,
  alreadyActive: boolean,
  navigate: (e?: MouseEvent) => Promise<void | NavigationFailure>,
) {
  const target = event.currentTarget instanceof HTMLElement ? event.currentTarget : null
  const seq = ++navClickSeq
  let failure: void | NavigationFailure
  try {
    failure = await navigate(event)
  } catch {
    return
  }
  // 总纲 3.4 / 3.5：仅在路由确实切换至当前点击目标且未被更新点击抢占时触发点亮与星角动效。
  if (
    !alreadyActive &&
    target &&
    target.isConnected &&
    seq === navClickSeq &&
    !failure &&
    isRouteActive(path)
  ) {
    nkFlash(target)
  }
}

onMounted(() => {
  if (pluginStore.pluginSummariesWithStatus.length === 0) {
    void pluginStore.fetchPluginSummaries().catch(error => {
      console.warn('Sidebar plugin refresh failed:', error)
    })
  }
})
</script>

<style scoped>
.sidebar { position: relative; min-height: 0; height: 100%; display: flex; flex-direction: column; padding: 0; }
.sidebar-nav { display: flex; flex-direction: column; gap: 4px; flex: 1; min-height: 0; overflow: hidden auto; padding: 6px 14px 12px 12px; }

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

.nav-item {
  position: relative; display: flex; align-items: center; gap: 10px; flex: none; width: 100%; min-height: 38px;
  padding: 0 14px 0 12px; border: var(--nk-stroke) solid transparent; border-radius: var(--nk-r-ctl);
  background: transparent; color: var(--nk-ink-sky); font: var(--nk-fw-text) var(--nk-fs-md) / 1 var(--nk-font);
  letter-spacing: calc(var(--nk-ls, 1) * .12em); cursor: pointer; text-align: left;
  transition: background-color var(--nk-t-base), color var(--nk-t-base), box-shadow var(--nk-t-fast), filter var(--nk-t-base), transform var(--nk-t-fast);
}
.nav-item:hover { background: var(--nk-primary-soft); color: var(--nk-ink); box-shadow: var(--nk-hover-ring); }
.nav-item:active { transform: scale(var(--nk-press)); }
.nav-item--active { color: var(--nk-on-lit); background: var(--nk-lit) border-box; font-weight: 500; box-shadow: var(--nk-lit-shadow), var(--nk-lit-glow); --nk-starcorner-inset: var(--nk-stroke); --nk-starcorner-size: 9px; }
.nav-item--active:hover { color: var(--nk-on-lit); background: var(--nk-lit) border-box; filter: var(--nk-hover); box-shadow: var(--nk-hover-ring), var(--nk-lit-shadow), var(--nk-lit-glow); }
.nav-item--sub { min-height: 34px; padding-left: 26px; font-size: var(--nk-fs-sm); color: var(--nk-ink-sky-2); }
.nav-item--sub.nav-item--active { color: var(--nk-on-lit); }

.nav-item__icon { font-size: 17px; flex-shrink: 0; width: 20px; height: 20px; display: flex; align-items: center; justify-content: center; color: var(--nk-icon); transition: color var(--nk-t-base); }
.nav-item:not(.nav-item--active):hover .nav-item__icon { color: var(--nk-ink); }
.nav-item--active .nav-item__icon { color: var(--nk-on-lit); }
.nav-item__label { min-width: 0; flex: 1; line-height: 1.4; white-space: nowrap; overflow-x: clip; overflow-y: visible; text-overflow: ellipsis; text-box: trim-both cap alphabetic; }

.nav-divider { flex: none; height: 1px; margin: 8px 10px; background: var(--nk-line-strong); opacity: .7; }
.nav-group-label { font: var(--nk-type-group); letter-spacing: var(--nk-type-group-track); color: var(--nk-ink-sky-2); white-space: nowrap; text-box: trim-both cap alphabetic; }
.adapter-links { display: flex; flex-direction: column; gap: 4px; }
.nav-group-toggle { display: flex; align-items: center; justify-content: space-between; min-height: 32px; padding: 4px 12px; border: 0; border-radius: var(--nk-r-row); color: var(--nk-ink-sky-2); background: transparent; cursor: pointer; transition: background-color var(--nk-t-base), color var(--nk-t-base); }
.nav-group-toggle:hover, .nav-group-toggle--active { color: var(--nk-ink); background: var(--nk-primary-soft); }
.nav-group-chevron { color: var(--nk-icon); transition: transform var(--nk-t-base) var(--nk-ease); }
.nav-group-chevron:not(.is-open) { transform: rotate(-90deg); }

/* Sidebar footer customization bar */
.sidebar-footer {
  flex: none; padding: 8px 14px 12px 12px; border-top: 1px solid color-mix(in srgb, var(--nk-line-strong) 65%, transparent);
}
.sidebar-customize-btn {
  display: flex; align-items: center; gap: 10px; width: 100%; min-height: 34px; padding: 0 12px;
  border: 0; border-radius: var(--nk-r-ctl); background: transparent; color: var(--nk-ink-sky-2);
  font: var(--nk-fw-text) var(--nk-fs-sm) / 1 var(--nk-font); letter-spacing: calc(var(--nk-ls, 1) * .08em);
  cursor: pointer; text-align: left;
  transition: background-color var(--nk-t-base), color var(--nk-t-base), transform var(--nk-t-fast);
}
.sidebar-customize-btn:hover { background: var(--nk-primary-soft); color: var(--nk-ink); }
.sidebar-customize-btn:active { transform: scale(var(--nk-press)); }
.sidebar-customize-btn__icon-wrap { position: relative; display: flex; align-items: center; justify-content: center; flex-shrink: 0; }
.sidebar-customize-btn__icon { display: block; width: 16px; height: 16px; color: var(--nk-icon); }
.sidebar-customize-btn__dot {
  position: absolute; top: -2px; right: -3px; width: 6px; height: 6px; border-radius: 50%;
  background: var(--nk-primary);
}
.sidebar-customize-btn__label { flex: 1; min-width: 0; white-space: nowrap; overflow-x: clip; overflow-y: visible; text-overflow: ellipsis; text-box: trim-both cap alphabetic; }
.sidebar-customize-btn__count {
  flex-shrink: 0; min-width: 18px; height: 18px; padding: 0 5px; border-radius: var(--nk-r-pill);
  background: var(--nk-primary-soft); color: var(--nk-primary-ink-base);
  font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; font-size: var(--nk-fs-xs); font-weight: 500;
  line-height: 18px; text-align: center; letter-spacing: 0;
}

.sidebar--collapsed .sidebar-nav { padding: 6px 10px 12px; }
.sidebar--collapsed :is(.nav-group-label, .nav-item__label, .sidebar-customize-btn__label, .sidebar-customize-btn__count) { display: none; }
.sidebar--collapsed :is(.nav-group-toggle, .nav-item, .nav-item--sub, .sidebar-customize-btn) { justify-content: center; padding-inline: 0; --nk-starcorner-size: 7px; }
.sidebar--collapsed .nav-divider { margin-inline: 6px; }
.sidebar--collapsed .sidebar-footer { padding: 8px 10px 12px; }

@media (max-width: 640px) {
  .sidebar-nav { padding: 6px 10px 12px; }
  .nav-item__label, .nav-group-label, .sidebar-customize-btn__label, .sidebar-customize-btn__count { display: none; }
  .nav-group-toggle, .nav-item, .nav-item--sub, .sidebar-customize-btn { justify-content: center; padding-inline: 0; --nk-starcorner-size: 7px; }
  .nav-divider { margin-inline: 6px; }
  .sidebar-footer { display: none; }
}
@media (prefers-reduced-motion: reduce) {
  .nav-item, .nav-item__icon, .nav-group-toggle, .nav-group-chevron,
  .sidebar-edge-toggle, .sidebar-edge-toggle__icon,
  .sidebar-customize-btn { transition: none; }
}
</style>
