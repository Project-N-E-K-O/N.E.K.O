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
              <svg class="dev-icon" viewBox="0 0 24 24" focusable="false">
                <path v-for="d in ICONS[row.icon]" :key="d" :d="d" />
              </svg>
            </span>
            <span class="dev-row__main">
              <span class="dev-row__title">{{ row.title }}</span>
              <span class="dev-row__line">{{ row.line }}</span>
            </span>
            <svg class="dev-icon dev-row__trail" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="m9 6 6 6-6 6" /></svg>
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
const { t } = useI18n({ useScope: 'global' })
const pluginStore = usePluginStore()

// The library's line icons (static/avatar/avatar-ui-icons.js); its circles and rectangles are written as paths here.
const ICONS = {
  flask: ['M9.5 3.5h5M10.5 3.5v6L5 18.5A1.5 1.5 0 0 0 6.3 20.7h11.4A1.5 1.5 0 0 0 19 18.5l-5.5-9v-6M8 14.5h8'],
  export: ['M10.5 5H6.5A2.5 2.5 0 0 0 4 7.5v8A2.5 2.5 0 0 0 6.5 18H8v3l3.6-3h4.9a2.5 2.5 0 0 0 2.5-2.5V13', 'M14.5 3.5h6v6M20.5 3.5l-7 7'],
  chat: ['M5 5.5h14A1.5 1.5 0 0 1 20.5 7v8a1.5 1.5 0 0 1-1.5 1.5h-6L8.5 20v-3.5H5A1.5 1.5 0 0 1 3.5 15V7A1.5 1.5 0 0 1 5 5.5Z', 'M8.5 11v.1M12 11v.1M15.5 11v.1'],
  signal: ['M4 9.5a12 12 0 0 1 16 0M7 13a7.5 7.5 0 0 1 10 0M10 16.5a3 3 0 0 1 4 0', 'M12 19.4v.2'],
  screen: ['M6 4.5h12A2.5 2.5 0 0 1 20.5 7v7a2.5 2.5 0 0 1-2.5 2.5H6A2.5 2.5 0 0 1 3.5 14V7A2.5 2.5 0 0 1 6 4.5Z', 'M8.5 20h7M12 16.5V20'],
  bolt: ['M13 2.5 5 13.5h6l-1 8 8-11h-6l1-8Z'],
  key: ['M8 11.5a4 4 0 1 1 0 8 4 4 0 0 1 0-8Z', 'M11 12.5 20 3.5M16 7.5l3 3M13.5 10l2 2'],
  planet: ['M12 7a5 5 0 1 1 0 10 5 5 0 0 1 0-10Z', 'M2.91 15.67A9.8 3.3 -22 0 0 21.09 8.33M2.91 15.67A9.8 3.3 -22 0 1 6.03 11.42M15.9 7.44A9.8 3.3 -22 0 1 21.09 8.33'],
  sliders: ['M4 7h9M17 7h3M4 12h3M11 12h9M4 17h11M19 17h1', 'M15 5a2 2 0 1 1 0 4 2 2 0 0 1 0-4ZM9 10a2 2 0 1 1 0 4 2 2 0 0 1 0-4ZM17 15a2 2 0 1 1 0 4 2 2 0 0 1 0-4Z'],
  props: ['M11 5.5a7.5 7.5 0 1 1 0 15 7.5 7.5 0 0 1 0-15Z', 'M8.3 11.6v.1M13.7 11.6v.1M8.2 15.3c1.6 1.4 4 1.4 5.6 0', 'M19.2 2.8c.25 1.5 1 2.25 2.5 2.5-1.5.25-2.25 1-2.5 2.5-.25-1.5-1-2.25-2.5-2.5 1.5-.25 2.25-1 2.5-2.5Z'],
} as const
type Icon = keyof typeof ICONS
type Row = { key: string; icon: Icon; to: string; title: string; line: string; guideId?: string }

/** A row named after its page; the developer center's own pages come with their redesign. */
const page = (id: string, icon: Icon, to: string, guideId?: string): Row => ({
  key: id, icon, to, guideId, title: w(`rows.${id}.title`), line: w(`rows.${id}.line`),
})

const adapters = computed(() => pluginStore.pluginSummariesWithStatus.filter((plugin) => plugin.type === 'adapter' && plugin.id === 'mcp_adapter'))

const groups = computed(() => [
  {
    id: 'build',
    rows: [
      page('forge', 'flask', '/plugins/_forge'),
      page('packages', 'export', '/packages'),
      page('feedback', 'chat', '/workbench/feedback'),
    ],
  },
  {
    id: 'run',
    rows: [
      // The plugin tutorial (overview page) points at these two rows.
      page('runs', 'signal', '/runs', 'dev-center-runs'),
      page('logs', 'screen', '/logs/_server', 'dev-center-server-logs'),
      page('overview', 'bolt', '/plugins/_overview'),
      page('runtimeScheduler', 'sliders', '/plugins/_runtime?view=developer'),
    ],
  },
  {
    id: 'connect',
    rows: [
      page('models', 'key', '/model-api'),
      // The MCP servers are connected in the plugin that holds them (as the MCP tools page says).
      page('mcp', 'planet', '/plugins/mcp_adapter'),
      page('runtime', 'sliders', '/familiars/runtime'),
      // Keep the entry list bounded. Other adapters live in the platform catalog.
      { key: 'platforms', icon: 'props', to: '/adapters', title: t('nav.platformAdapters'), line: w('rows.adapter.line') } as Row,
      ...adapters.value.map((adapter): Row => ({
        key: `adapter:${adapter.id}`, icon: 'props', to: `/adapter/${encodeURIComponent(adapter.id)}/ui`,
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
.dev-icon { width: 20px; height: 20px; fill: none; stroke: currentColor; stroke-width: 1.5; stroke-linecap: round; stroke-linejoin: round; }
.dev-row__trail { width: 16px; height: 16px; color: var(--nk-ink-3); }
@media (prefers-reduced-motion: reduce) { .dev-row { transition: none; } }
</style>
