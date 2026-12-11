/**
 * Buttons a tab puts in its entry's head (a search, a filter, "more"), by "entry:tab". They stay in
 * the head while the page under it swaps; switching tabs swaps them at once, with the head left in
 * place. Each comes with its page, not with the first screen: the components load when first shown.
 *
 * A page and its head buttons are two components: what they share lives in a module both import
 * (e.g. components/plugin/console/installedView.ts).
 */
import { defineAsyncComponent, type Component } from 'vue'
import type { ConsolePlace } from './consoleNav'

// The same buttons on its three tabs: one component, so they stay put while the tabs change.
const knowledgeHeadActions = defineAsyncComponent(() => import('@/components/knowledge/KnowledgeHeadActions.vue'))

const HEAD_ACTIONS: Readonly<Record<string, Component>> = {
  'plugins:installed': defineAsyncComponent(() => import('@/components/plugin/console/InstalledHeadActions.vue')),
  'plugins:market': defineAsyncComponent(() => import('@/components/plugin/console/MarketHeadActions.vue')),
  'knowledge:overview': knowledgeHeadActions,
  'knowledge:entries': knowledgeHeadActions,
  'knowledge:packs': knowledgeHeadActions,
}

export function headActionsOf(place: ConsolePlace): Component | null {
  if (!place.section || !place.tab) return null
  return HEAD_ACTIONS[`${place.section}:${place.tab}`] ?? null
}
