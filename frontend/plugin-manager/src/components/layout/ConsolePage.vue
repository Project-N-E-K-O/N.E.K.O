<template>
  <div
    class="console-page"
    :class="{ 'console-page--fill': fill, 'console-page--staged': staged }"
    :data-section="place.section ?? undefined"
  >
    <template v-if="staged && section">
      <!-- The entry's head: its name and one line on where it stands. Stays while its tabs change. -->
      <header class="console-head">
        <h1 class="console-head__title">{{ t(section.label) }}</h1>
        <p v-if="status" class="console-head__status" data-testid="console-status">{{ status }}</p>
        <!-- Everyone asleep: woken from here as well as with the switch in the titlebar. -->
        <el-button v-if="section.id === 'familiars' && powerEnabled === false" class="console-head__wake" data-testid="console-wake" @click="flipPower?.(true)">{{ t('console.powerWake') }}</el-button>
        <!--
          The buttons of the head: the tab's own (a search, a filter, "more"), which change with the tab while
          the head stays; or those a page teleports here (`useConsoleHead`). Hidden while there are none.
        -->
        <div ref="actions" class="console-head__actions" :data-head-actions="headActions ? place.tab : undefined">
          <component :is="headActions" v-if="headActions" />
        </div>
      </header>
      <ConsoleTabs v-if="section.tabs.length > 1" :tabs="section.tabs" :current="place.tab" :label="t(section.label)" />
    </template>
    <div class="console-body">
      <slot />
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * The content of the window under the titlebar, for one entry of the sidebar or one page opened
 * from it. Given the route it was made for: while it fades out after another entry was chosen, it
 * keeps showing what it showed.
 *
 * On one of the entry's tabs: the entry's head and tabs above, the page below with its own heading
 * left out (`useConsoleEmbedded`) and laid out in the stage's width. On a page opened from an entry:
 * the page as it always was (the sidebar's entry, still lit, leads back to the entry; a back link
 * in a head of their own comes with each page's redesign).
 */
import { computed, provide, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { usePluginStore } from '@/stores/plugin'
import { flipPower, powerEnabled } from '@/composables/usePowerState'
import ConsoleTabs from './ConsoleTabs.vue'
import { CONSOLE_HEAD, CONSOLE_PLACE, placeOf, sectionById, type RouteLike } from './consoleNav'
import { headActionsOf } from './consoleHeadActions'

const props = defineProps<{ route: RouteLike }>()
/** Statuses of a plugin that stopped against its will (the same set the Installed tab calls errors). */
const PLUGIN_ERROR_STATUSES: ReadonlySet<string> = new Set(['crashed', 'load_failed', 'source_missing'])
const { t } = useI18n()
const pluginStore = usePluginStore()

const place = computed(() => placeOf(props.route))
provide(CONSOLE_PLACE, place)
// What the page says of where things stand, and where its buttons go.
const pageStatus = ref<string | null>(null)
const actions = ref<HTMLElement | null>(null)
provide(CONSOLE_HEAD, { status: pageStatus, actions })
const section = computed(() => (place.value.section ? sectionById(place.value.section) : null))
const staged = computed(() => !!place.value.tab)
// Pages bound to the height of the window (lists and logs scrolling on their own).
const fill = computed(() => props.route.meta.fill === true)
const headActions = computed(() => headActionsOf(place.value))

const status = computed(() => {
  switch (place.value.section) {
    case 'familiars':
      if (powerEnabled.value === false) return t('console.familiarsStatusOff')
      // The home page says where things stand among the familiars; the other tabs, what the entry is.
      return (place.value.tab === 'now' && pageStatus.value) || t('console.familiarsStatus')
    case 'plugins': {
      // The market's head carries its own buttons and no count of what is installed.
      if (place.value.tab === 'market') return ''
      // Said once both what is installed and what runs were read: a count read halfway would be wrong.
      if (!pluginStore.pluginSummarySnapshotLoaded || !pluginStore.pluginStatusSnapshotLoaded) return ''
      const plugins = pluginStore.pluginSummariesWithStatus
      const counts = {
        count: plugins.length,
        running: plugins.filter((plugin) => plugin.status === 'running' || plugin.status === 'standby').length,
      }
      const failed = plugins.filter((plugin) => PLUGIN_ERROR_STATUSES.has(plugin.status)).length
      return failed > 0
        ? t('console.pluginsStatusFailed', { ...counts, failed })
        : t('console.pluginsStatus', counts)
    }
    case 'knowledge':
      return pageStatus.value || t('console.knowledgeStatus')
    case 'settings':
      return t('console.settingsStatus')
    case 'developer':
      return t('console.developerStatus')
    default:
      return ''
  }
})
</script>

<style scoped>
.console-page { position: relative; display: flex; flex-direction: column; min-height: 100%; box-sizing: border-box; }
.console-page--fill { height: 100%; min-height: 0; }

/* The stage: the entries' pages share one width and one left edge with their head. */
.console-page--staged { width: 100%; max-width: var(--console-stage-w); margin-inline: auto; padding: var(--nk-s-6) var(--console-gutter) 0; }
.console-head { display: flex; align-items: baseline; flex-wrap: wrap; gap: 6px var(--nk-s-5); min-height: 48px; margin: 0 0 var(--nk-s-3); }
.console-head__title { margin: 0; color: var(--nk-ink); font: var(--nk-fw-thin) var(--nk-fs-2xl) / 1.2 var(--nk-font-display); letter-spacing: calc(var(--nk-ls, 1) * .22em); white-space: nowrap; }
.console-head__status { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); font-size: var(--nk-fs-md); letter-spacing: var(--nk-type-hint-track); }
.console-head__wake { align-self: center; height: 34px; padding: 0 18px; }
.console-head__actions { display: flex; align-items: center; gap: var(--nk-s-3); min-width: 0; margin-inline-start: auto; align-self: center; }
.console-head__actions:empty { display: none; }

.console-body { position: relative; display: flex; flex-direction: column; flex: 1 0 auto; min-width: 0; }
.console-page--fill > .console-body { flex: 1 1 0; min-height: 0; }
.console-page--staged > .console-body { padding-top: var(--nk-s-6); }
/* The old pages keep their own width and margins when they stand alone; under a head, the stage sets them. */
.console-page--staged > .console-body > :deep(*) { max-width: none; margin-inline: 0; padding-inline: 0; padding-top: 0; }
</style>
