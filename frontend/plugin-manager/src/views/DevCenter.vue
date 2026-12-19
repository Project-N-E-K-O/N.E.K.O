<template>
  <div class="dev-center" data-testid="dev-center">
    <section v-for="group in groups" :key="group.id" class="dev-group" :data-group="group.id">
      <h2 class="dev-group__title">{{ w(`groups.${group.id}`) }}</h2>
      <div class="nk-card dev-list">
        <router-link v-for="row in group.rows" :key="row.key" :to="row.to" custom v-slot="{ href, navigate }">
          <a
            :href="href"
            class="dev-row"
            :data-row="row.key"
            :data-yui-guide-id="row.guideId || null"
            @click="navigate"
          >
            <span class="dev-row__lead" aria-hidden="true">
              <NekoIcon :icon="row.icon" class="dev-row__icon" />
            </span>
            <span class="dev-row__main">
              <span class="dev-row__title">{{ row.title }}</span>
              <span class="dev-row__line">{{ row.line }}</span>
            </span>
            <NekoIcon :icon="iconChevRight" class="dev-row__trail" />
          </a>
        </router-link>
      </div>
    </section>
  </div>
</template>

<script setup lang="ts">
/**
 * The developer center's landing page: one list row for each page a plugin author or someone
 * looking into a problem needs, in three groups. The pages are the ones that were in the sidebar
 * before; their own redesign comes later.
 */
import { computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  iconBoxEntry, iconChartEntry, iconChatEntry, iconChevRight, iconFlaskEntry, iconKeyEntry, iconListEntry, iconLogsEntry,
  iconPlanetEntry, iconPlugEntry, iconSlidersEntry, iconStackEntry, type NekoIconDef,
} from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { usePluginStore } from '@/stores/plugin'
import enUS from '@/i18n/dev-center/en-US'
import es from '@/i18n/dev-center/es'
import ja from '@/i18n/dev-center/ja'
import ko from '@/i18n/dev-center/ko'
import pt from '@/i18n/dev-center/pt'
import ru from '@/i18n/dev-center/ru'
import zhCN from '@/i18n/dev-center/zh-CN'
import zhTW from '@/i18n/dev-center/zh-TW'

// The words come with this page (it is not on the first screen), all languages together, and are
// translated in a scope of their own that follows the page's language.
const { t: w } = useI18n({
  useScope: 'local', inheritLocale: true, fallbackLocale: 'zh-CN', missingWarn: false, fallbackWarn: false,
  messages: { 'zh-CN': zhCN, 'zh-TW': zhTW, 'en-US': enUS, ja, ko, es, pt, ru },
})
const pluginStore = usePluginStore()

// Entry icons from the registry (static/avatar/avatar-ui-icons.js): paper cut by day, fine line by night.
type Icon = NekoIconDef
type Row = { key: string; icon: Icon; to: string; title: string; line: string; guideId?: string }

/** A row named after its page; the developer center's own pages come with their redesign. */
const page = (id: string, icon: Icon, to: string, guideId?: string): Row => ({
  key: id, icon, to, guideId, title: w(`rows.${id}.title`), line: w(`rows.${id}.line`),
})

const adapters = computed(() => pluginStore.pluginSummariesWithStatus.filter((plugin) => plugin.type === 'adapter'))

const groups = computed(() => [
  {
    id: 'build',
    rows: [
      page('forge', iconFlaskEntry, '/plugins/_forge'),
      page('packages', iconBoxEntry, '/packages'),
      page('feedback', iconChatEntry, '/workbench/feedback'),
    ],
  },
  {
    id: 'run',
    rows: [
      // The plugin tutorial (overview page) points at these two rows.
      page('runs', iconListEntry, '/runs', 'dev-center-runs'),
      page('logs', iconLogsEntry, '/logs/_server', 'dev-center-server-logs'),
      page('overview', iconChartEntry, '/plugins/_overview'),
      page('runtimeScheduler', iconSlidersEntry, '/plugins/_runtime?view=developer'),
    ],
  },
  {
    id: 'connect',
    rows: [
      page('models', iconKeyEntry, '/model-api'),
      // The MCP servers are connected in the plugin that holds them (as the MCP tools page says).
      page('mcp', iconPlanetEntry, '/plugins/mcp_adapter'),
      page('runtime', iconStackEntry, '/familiars/runtime'),
      // One row for each installed adapter. The id goes into the path encoded: `#`, `?` or `/` in it
      // would otherwise break the address and open an empty page.
      ...adapters.value.map((adapter): Row => ({
        key: `adapter:${adapter.id}`, icon: iconPlugEntry, to: `/adapter/${encodeURIComponent(adapter.id)}/ui`,
        title: adapter.name || adapter.id, line: w('rows.adapter.line'),
      })),
    ],
  },
])

onMounted(() => {
  if (!pluginStore.pluginSummarySnapshotLoaded) {
    void pluginStore.fetchPluginSummaries().catch((error) => {
      console.warn('[dev-center] adapters could not be read', error)
    })
  }
})
</script>

<style scoped>
.dev-center { display: flex; flex-direction: column; gap: var(--nk-s-8); padding-bottom: var(--nk-s-10); }
.dev-group__title { margin: 0 4px var(--nk-s-3); color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.dev-list { display: flex; flex-direction: column; padding: var(--nk-s-2) var(--nk-s-3); }
.dev-row {
  position: relative; display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; gap: var(--nk-s-5);
  min-height: 64px; padding: 12px var(--nk-s-4); box-sizing: border-box; border-radius: var(--nk-r-row);
  color: var(--nk-ink); text-decoration: none; cursor: pointer;
  transition: background-color var(--nk-t-base), transform var(--nk-t-fast) var(--nk-ease);
}
/* A straight hairline between rows, inset from the rounded ends; gone around the row under the pointer. */
.dev-row + .dev-row::before { content: ""; position: absolute; top: 0; left: var(--nk-s-4); right: var(--nk-s-4); height: 1px; background: var(--nk-line); pointer-events: none; }
.dev-row:hover { background: var(--nk-primary-soft); }
.dev-row:hover::before, .dev-row:hover + .dev-row::before { opacity: 0; }
.dev-row:active { transform: scale(.995); }
.dev-row:focus-visible { outline: 2px solid var(--nk-primary); outline-offset: -2px; }
.dev-row__lead { display: grid; place-items: center; width: 36px; height: 36px; border-radius: var(--nk-r-ctl); background: var(--nk-primary-soft); color: var(--nk-icon); }
.dev-row__main { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.dev-row__title { font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dev-row__line { color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
/* 22px in the 36px tile: whole pixels on every side. */
.dev-row__icon { width: 22px; height: 22px; }
.dev-row__trail { width: 16px; height: 16px; color: var(--nk-ink-3); }
@media (prefers-reduced-motion: reduce) { .dev-row { transition: none; } }
</style>
