<template>
  <ConsoleCard
    class="plugin-tile"
    :title="name"
    :desc="desc"
    :to="detailTo"
    :open-label="w('installed.openLabel', { name })"
    :data-plugin-id="plugin.id"
    :data-state="state.kind"
    data-yui-guide-id="plugin-list-card"
    @contextmenu="onContextMenu"
  >
    <template #corner><PluginCardMotif :plugin-id="plugin.id" /></template>
    <template v-if="plugin.type === 'adapter' || showId || partly" #meta>
      <span v-if="plugin.type === 'adapter'" class="plugin-tile__chip" data-testid="plugin-tile-adapter">{{ w('installed.adapter') }}</span>
      <!-- Two plugins with one name: the id tells them apart. -->
      <span v-if="showId" class="plugin-tile__id" data-testid="plugin-identity">ID: {{ plugin.id }}</span>
      <!-- What it may do could not all be confirmed: said on the card, as the old list did. -->
      <span v-if="partly" class="plugin-tile__chip plugin-tile__chip--warn" :title="t('pluginConsent.findings.partialTagHint')" data-testid="plugin-blind-spots">
        {{ t('pluginConsent.findings.partialTag') }}
      </span>
    </template>
    <template #foot>
      <StateDot :kind="state.kind" :text="state.text" />
      <router-link v-if="state.kind === 'error'" class="plugin-tile__link" :to="diagnoseTo" data-testid="plugin-tile-diagnose">
        {{ w('installed.diagnose') }}
      </router-link>
      <span class="plugin-tile__end">
        <el-switch
          :model-value="used"
          :loading="switching"
          :disabled="switching || starting"
          :aria-label="w('installed.switchLabel', { name })"
          data-testid="plugin-tile-switch"
          @update:model-value="emit('toggle', !!$event)"
        />
        <ActionMenu
          ref="menu"
          size="sm"
          :items="menuItems"
          :label="w('installed.cardMore', { name })"
          testid="plugin-tile-more"
          :trigger-guide-id="guideAnchor ? 'plugin-list-card-more' : undefined"
          :menu-guide-id="guideAnchor ? 'plugin-list-context-menu' : undefined"
          @select="onSelect"
        />
      </span>
    </template>
  </ConsoleCard>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import ConsoleCard from '@/components/console/ConsoleCard.vue'
import StateDot, { type StateKind } from '@/components/console/StateDot.vue'
import ActionMenu, { type ActionMenuItem } from '@/components/console/ActionMenu.vue'
import type { ConsoleIconName } from '@/components/console/ConsoleIcon.vue'
import PluginCardMotif from '@/components/plugin/PluginCardMotif.vue'
import type { ResolvedPluginListAction } from '@/composables/usePluginListContextActions'
import type { PluginWorkbenchItem } from '@/composables/usePluginWorkbench'
import { isPartlyUnconfirmed } from '@/utils/pluginCapabilities'
import { ERROR_STATUSES } from './installedView'
import { inUse } from './usePluginUseSwitch'
import { usePluginConsoleWords } from './words'

const props = defineProps<{
  plugin: PluginWorkbenchItem
  /** What its "more" menu and a right click offer (built in-app and declared by the plugin). */
  actions: readonly ResolvedPluginListAction[]
  hasUpdate?: boolean
  switching?: boolean
  /** The card the tutorial points at (the first one). */
  guideAnchor?: boolean
  /** Another installed plugin has the same name: show the id. */
  showId?: boolean
}>()

const emit = defineEmits<{ toggle: [on: boolean]; action: [action: ResolvedPluginListAction]; source: [] }>()
const { t } = useI18n()
const { w } = usePluginConsoleWords()
const partly = computed(() => isPartlyUnconfirmed(props.plugin.consent))
// Where it came from: one more entry of the menu, kept here until the plugin's own page shows it.
// The menu reports commands in two spaces, so a plugin's own action can have any id, `__source` too.
const SOURCE_ITEM = '__source'
const SOURCE_COMMAND = 'tile:source'
const ACTION_COMMAND = 'action:'
const hasSource = computed(() => props.plugin.source === 'project'
  || (!!props.plugin.install_source?.source && props.plugin.install_source.source !== 'unknown'))
const menu = ref<InstanceType<typeof ActionMenu> | null>(null)

const name = computed(() => props.plugin.displayName || props.plugin.name || props.plugin.id)
// The one line about it: left out when the plugin says nothing about itself.
const desc = computed(() => (props.plugin.displayShortDescription || props.plugin.displayDescription || '').trim())
const encodedId = computed(() => encodeURIComponent(props.plugin.id))
const detailTo = computed(() => `/plugins/${encodedId.value}`)
// The diagnosis page comes with the developer center; until then its log is the place to look.
const diagnoseTo = computed(() => ({ path: `/plugins/${encodedId.value}`, query: { tab: 'logs' } }))
// The switch shows whether it is in use (running, or set to start with N.E.K.O); while the host is
// starting it, there is nothing to flip yet.
const used = computed(() => inUse(props.plugin))
const starting = computed(() => props.plugin.status === 'loading' || props.plugin.status === 'pending')

const state = computed<{ kind: StateKind; text: string }>(() => {
  const status = props.plugin.status || 'stopped'
  if (ERROR_STATUSES.has(status)) return { kind: 'error', text: w('installed.state.stopped') }
  if (props.hasUpdate) return { kind: 'update', text: w('installed.filter.update') }
  if (status === 'running') return { kind: 'on', text: w('installed.state.running') }
  // In use but not running now (stopped from its menu): it comes back with N.E.K.O, so the dot is
  // grey like an unused one's, but its words say "stopped", not "off".
  if (used.value && status !== 'loading' && status !== 'pending' && status !== 'dependencies_pending') {
    return { kind: 'off', text: w('installed.state.stopped') }
  }
  if (status === 'loading') return { kind: 'wait', text: w('installed.state.starting') }
  if (status === 'pending') return { kind: 'wait', text: w('installed.state.waiting') }
  if (status === 'dependencies_pending') return { kind: 'wait', text: w('installed.state.deps') }
  return { kind: 'off', text: w('installed.state.off') }
})

const ICON_OF: Record<string, ConsoleIconName> = {
  open_detail: 'detail', open_config: 'sliders', open_logs: 'logs', open_panel: 'panel', open_guide: 'guide',
  open_ui: 'external', start: 'play', stop: 'stop', reload: 'refresh', build: 'build', delete: 'trash',
}

/**
 * The right-click menu's actions, in four groups: where to go, the process, what the plugin
 * itself offers, and packing / removing it (removing last, in the danger color).
 */
const menuItems = computed<ActionMenuItem[]>(() => {
  const nav = props.actions.filter((action) => action.sectionKey === 'navigation')
  const runtime = props.actions.filter((action) => action.sectionKey === 'runtime')
  const own = props.actions.filter((action) => action.sectionKey === 'plugin' && action.source === 'plugin')
  const tail = props.actions.filter((action) => action.sectionKey === 'plugin' && action.source === 'builtin')
  const items: ActionMenuItem[] = []
  for (const group of [nav, runtime, own, tail]) {
    group.forEach((action, index) => {
      if (group === tail && index === 0 && hasSource.value) {
        items.push({ id: SOURCE_ITEM, command: SOURCE_COMMAND, label: w('installed.source'), icon: 'box', note: w('installed.menu.later'), divided: true })
      }
      items.push({
        id: action.id,
        command: `${ACTION_COMMAND}${action.id}`,
        label: action.label,
        icon: ICON_OF[action.id] ?? 'action',
        disabled: action.disabled,
        danger: action.id === 'delete',
        divided: index === 0 && items.length > 0 && !(group === tail && hasSource.value),
      })
    })
  }
  return items
})

function onSelect(command: string) {
  if (command === SOURCE_COMMAND) {
    emit('source')
    return
  }
  if (!command.startsWith(ACTION_COMMAND)) return
  const id = command.slice(ACTION_COMMAND.length)
  const action = props.actions.find((candidate) => candidate.id === id)
  if (action && !action.disabled) emit('action', action)
}

// A right click opens the same menu as the "more" button.
function onContextMenu(event: MouseEvent) {
  if (props.actions.length === 0) return
  event.preventDefault()
  menu.value?.open()
}

defineExpose({ openMenu: () => menu.value?.open() })
</script>

<style scoped>
/* The corner art: bigger than on the old cards, reaching out past the corner so the card's
   round edge cuts it like a sticker on the corner; faded at the bottom and left, under the words. */
.plugin-tile :deep(.plugin-card-motif) {
  --motif-rest-opacity: calc(.31 - var(--motif-day-mix) * .06);
  --motif-hover-opacity: calc(.45 - var(--motif-day-mix) * .09);
  top: -16px; right: -16px; width: clamp(92px, 34%, 114px);
  -webkit-mask-image: radial-gradient(120% 115% at 94% 6%, black 46%, transparent 92%);
  mask-image: radial-gradient(120% 115% at 94% 6%, black 46%, transparent 92%);
}
.plugin-tile:hover :deep(.plugin-card-motif) { opacity: var(--motif-hover-opacity); transform: scale(1.03); }

.plugin-tile__chip {
  display: inline-flex; align-items: center; height: 22px; padding: 0 9px; border-radius: var(--nk-r-pill);
  background: var(--nk-surface-sunken); color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap;
}
.plugin-tile__chip--warn { background: var(--nk-warn-soft); color: var(--nk-warn); }
.plugin-tile__id { font-family: var(--nk-font-mono); letter-spacing: 0; }
.plugin-tile__link {
  color: var(--nk-primary-ink); font: var(--nk-type-note); font-weight: 500; letter-spacing: var(--nk-type-note-track);
  text-decoration: underline; text-decoration-color: color-mix(in srgb, var(--nk-primary-ink) 35%, transparent); text-underline-offset: 4px;
}
.plugin-tile__link:hover { text-decoration-color: currentColor; }
.plugin-tile__end { display: inline-flex; align-items: center; gap: var(--nk-s-2); margin-inline-start: auto; }
</style>
