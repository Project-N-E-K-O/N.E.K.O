<template>
  <nav ref="sidebar" class="sidebar" :class="{ 'sidebar--collapsed': collapsed }">
    <div v-if="!narrow" class="sidebar-toolbar">
      <button
        ref="sidebarToggle"
        class="sidebar-toggle nk-winbtn"
        type="button"
        :aria-label="t(collapsed ? 'nav.expandSidebar' : 'nav.collapseSidebar')"
        :title="t(collapsed ? 'nav.expandSidebar' : 'nav.collapseSidebar')"
        :aria-expanded="!collapsed"
        aria-controls="sidebar-navigation"
        @click="toggleCollapsed"
      >
        <el-icon aria-hidden="true"><DArrowRight v-if="collapsed" /><DArrowLeft v-else /></el-icon>
      </button>
    </div>

    <div id="sidebar-navigation" class="sidebar-nav">
      <router-link
        v-for="item in navItems"
        :key="item.path"
        :to="item.path"
        custom
        v-slot="{ isExactActive, navigate }"
      >
        <button
          class="nav-item"
          :class="{
            'nav-item--active nk-starcorner': isExactActive || isRouteActive(item.path),
            'nav-item--sub': item.sub,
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
          :class="{ 'nav-group-toggle--active': !adaptersExpanded && (route.path === '/adapters' || route.path.startsWith('/adapter/') || route.path.startsWith('/adapters/')) }"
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
              :to="adapter.path"
              custom
              v-slot="{ isActive, navigate }"
            >
              <button
                class="nav-item nav-item--sub"
                :class="{ 'nav-item--active nk-starcorner': isActive || isAdapterActive(adapter.id) }"
                :aria-label="adapter.name"
                :title="collapsed ? adapter.name : undefined"
                :aria-current="isActive || isAdapterActive(adapter.id) ? 'page' : undefined"
                @click="handleNavClick($event, adapter.path, isActive || isAdapterActive(adapter.id), navigate)"
              >
                <el-icon class="nav-item__icon"><Link /></el-icon>
                <span class="nav-item__label">{{ adapter.name }}</span>
              </button>
            </router-link>
          </div>
        </MotionTransition>
      </template>
    </div>
  </nav>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import type { Component } from 'vue'
import { useRoute, type NavigationFailure } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { usePluginStore } from '@/stores/plugin'
import MotionTransition from '@/motion/MotionTransition.vue'
import { nkFlash } from '@/motion/nkFlash'
import { useSidebarState } from '@/composables/useSidebarState'
import { Odometer, Box, VideoPlay, Monitor, Link, Collection, Connection, Tools, Setting, FolderOpened, HomeFilled, Lock, Tickets, DArrowLeft, DArrowRight, ArrowDown } from '@element-plus/icons-vue'

const emit = defineEmits<{ 'collapse-change': [collapsed: boolean] }>()
const sidebar = ref<HTMLElement | null>(null)
const sidebarToggle = ref<HTMLButtonElement | null>(null)
const { collapsed, narrow, toggleCollapsed } = useSidebarState()
watch(narrow, (value) => {
  if (value && document.activeElement === sidebarToggle.value) {
    sidebar.value?.querySelector<HTMLButtonElement>('.nav-item')?.focus()
  }
}, { flush: 'sync' })
watch(collapsed, (value) => emit('collapse-change', value), { immediate: true })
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

const adapters = computed(() => [
  { id: '@host:platforms', name: t('nav.platformAdapters'), path: '/adapters' },
  ...pluginStore.pluginSummariesWithStatus.filter((p) => p.type === 'adapter' && p.id === 'mcp_adapter').map(p => ({
    id: p.id, name: p.name, path: `/adapter/${encodeURIComponent(p.id)}/ui`,
  })),
])

function isAdapterActive(id: string): boolean {
  if (id !== '@host:platforms') return false
  return route.path === '/adapters' || route.path.startsWith('/adapters/') ||
    (route.path.startsWith('/adapter/') && route.path !== '/adapter/mcp_adapter/ui')
}

type NavItem = { path: string; icon: Component; label: string; guideId?: string; sub?: boolean }
// `sub`: what belongs to the entry above it, shown indented below it.
const navItems = computed<NavItem[]>(() => [
  { path: '/', icon: HomeFilled, label: t('power.nav.home') },
  { path: '/familiars/space', icon: FolderOpened, label: t('power.nav.space') },
  { path: '/familiars/commissions', icon: Tickets, label: t('power.nav.commissions'), sub: true },
  { path: '/familiars/runtime', icon: Setting, label: t('power.nav.runtime') },
  { path: '/familiars/mcp', icon: Link, label: t('power.nav.mcp'), sub: true },
  { path: '/plugins', icon: Box, label: t('nav.plugins'), guideId: 'sidebar-plugins' },
  { path: '/plugins/_overview', icon: Odometer, label: t('power.nav.overview'), guideId: 'sidebar-dashboard', sub: true },
  { path: '/plugins/_privacy', icon: Lock, label: t('nav.privacy'), sub: true },
  { path: '/plugins/_forge', icon: Tools, label: t('authoring.title'), sub: true },
  { path: '/knowledge', icon: Collection, label: t('nav.knowledge') },
  { path: '/model-api', icon: Connection, label: t('modelApi.title') },
  { path: '/runs', icon: VideoPlay, label: t('nav.runs'), guideId: 'sidebar-runs' },
  { path: '/logs/_server', icon: Monitor, label: t('nav.serverLogs'), guideId: 'sidebar-server-logs' },
])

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
.sidebar { position: relative; min-height: 0; height: 100%; display: flex; flex-direction: column; padding: 2px 0 12px; gap: 2px; }
.sidebar-toolbar { display: flex; justify-content: flex-end; padding: 0 12px 2px; flex-shrink: 0; }
.sidebar--collapsed .sidebar-toolbar { justify-content: center; padding-inline: 0; }
.sidebar-toggle { color: var(--nk-icon); }
.sidebar-toggle:hover { color: var(--nk-ink-sky); background: var(--nk-primary-soft); }
.sidebar-nav { display: flex; flex-direction: column; gap: 4px; flex: 1; min-height: 0; overflow: hidden auto; padding: 10px 14px 16px 12px; }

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
.nav-item__label { min-width: 0; line-height: 1.4; white-space: nowrap; overflow-x: clip; overflow-y: visible; text-overflow: ellipsis; text-box: trim-both cap alphabetic; }

.nav-divider { flex: none; height: 1px; margin: 8px 10px; background: var(--nk-line-strong); opacity: .7; }
.nav-group-label { font: var(--nk-type-group); letter-spacing: var(--nk-type-group-track); color: var(--nk-ink-sky-2); white-space: nowrap; text-box: trim-both cap alphabetic; }
.adapter-links { display: flex; flex-direction: column; gap: 4px; }
.nav-group-toggle { display: flex; align-items: center; justify-content: space-between; min-height: 32px; padding: 4px 12px; border: 0; border-radius: var(--nk-r-row); color: var(--nk-ink-sky-2); background: transparent; cursor: pointer; transition: background-color var(--nk-t-base), color var(--nk-t-base); }
.nav-group-toggle:hover, .nav-group-toggle--active { color: var(--nk-ink); background: var(--nk-primary-soft); }
.nav-group-chevron { color: var(--nk-icon); transition: transform var(--nk-t-base) var(--nk-ease); }
.nav-group-chevron:not(.is-open) { transform: rotate(-90deg); }

.sidebar--collapsed .sidebar-nav { padding: 10px 10px 16px; }
.sidebar--collapsed :is(.nav-group-label, .nav-item__label) { display: none; }
.sidebar--collapsed :is(.nav-group-toggle, .nav-item, .nav-item--sub) { justify-content: center; padding-inline: 0; --nk-starcorner-size: 7px; }
.sidebar--collapsed .nav-divider { margin-inline: 6px; }

@media (max-width: 640px) {
  .sidebar-nav { padding: 10px 10px 16px; }
  .nav-item__label, .nav-group-label { display: none; }
  .nav-group-toggle, .nav-item, .nav-item--sub { justify-content: center; padding-inline: 0; --nk-starcorner-size: 7px; }
  .nav-divider { margin-inline: 6px; }
}
@media (prefers-reduced-motion: reduce) {
  .nav-item, .nav-item__icon, .nav-group-toggle, .nav-group-chevron { transition: none; }
}
</style>
