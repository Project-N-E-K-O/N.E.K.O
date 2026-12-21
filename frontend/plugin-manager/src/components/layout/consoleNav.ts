/**
 * Where each page of the console sits: one of the four entries of the sidebar
 * (familiars, plugins, knowledge, settings) or the developer center below them,
 * and which tab of that entry it is.
 *
 * The paths are the ones the pages always had: an entry's tabs point at them, so
 * links from the main program and inside the console keep working. A page that is
 * no tab of its entry (a plugin's own page, a task, what the developer center
 * leads to) is opened from that entry and shows no head and tabs of the entry.
 */
import { computed, inject } from 'vue'
import type { ComputedRef, InjectionKey, Ref } from 'vue'
import type { LocationQuery, RouteMeta, RouteRecordNameGeneric } from 'vue-router'
import { iconBookEntry, iconCatEntry, iconFlask, iconGearEntry, iconPuzzleEntry, type NekoIconDef } from 'virtual:neko-icons'
import { SETTINGS_ADVANCED_PATH, SETTINGS_PATH } from '@/components/settings/cards'

export type SectionId = 'familiars' | 'plugins' | 'knowledge' | 'settings' | 'developer'

export interface ConsoleTab {
  id: string
  /** Key of the tab's name. */
  label: string
  to: string
}

export interface ConsoleSection {
  id: SectionId
  /** Key of the entry's name. */
  label: string
  /** Its icon from the registry (static/avatar/avatar-ui-icons.js): the four sections an entry icon (iconXEntry), the developer center's 16px one a small one. */
  icon: NekoIconDef
  /** Where the entry leads: its first tab. */
  to: string
  /** One tab is the entry's only page: no row of tabs is shown for it. */
  tabs: readonly ConsoleTab[]
  guideId?: string
}

/** The runtime page's tab that belongs to the familiars. The rest (the runtime itself, its plugins) are the developer
 * center's; the ones that were settings are cards of the settings' pages now (components/settings/cards.ts). */
export const FAMILIARS_RUNTIME_TAB = 'cron'

/** The knowledge base's tabs, one page (`?tab=`, the first one without). */
export const KNOWLEDGE_TABS = [
  { id: 'overview', label: 'knowledge.tabOverview' },
  { id: 'entries', label: 'knowledge.tabCatalog' },
  { id: 'packs', label: 'knowledge.tabPacks' },
] as const

const runtimeTab = (id: string) => `/familiars/runtime?tab=${id}`

export const SECTIONS: readonly ConsoleSection[] = [
  {
    id: 'familiars', label: 'nav.familiars', icon: iconCatEntry, to: '/',
    tabs: [
      { id: 'now', label: 'console.now', to: '/' },
      { id: 'commissions', label: 'power.nav.commissions', to: '/familiars/commissions' },
      { id: FAMILIARS_RUNTIME_TAB, label: 'power.runtime.tabs.cron', to: runtimeTab(FAMILIARS_RUNTIME_TAB) },
      { id: 'rules', label: 'console.rules', to: '/familiars/space' },
    ],
  },
  {
    id: 'plugins', label: 'nav.pluginsSection', icon: iconPuzzleEntry, to: '/plugins', guideId: 'sidebar-plugins',
    tabs: [
      { id: 'installed', label: 'console.installed', to: '/plugins' },
      { id: 'market', label: 'console.marketTab', to: '/market' },
      { id: 'privacy', label: 'console.privacyTab', to: '/plugins/_privacy' },
      { id: 'runtime', label: 'console.runtimeTab', to: '/plugins/_runtime' },
    ],
  },
  {
    id: 'knowledge', label: 'nav.knowledge', icon: iconBookEntry, to: '/knowledge',
    tabs: KNOWLEDGE_TABS.map(({ id, label }, index) => ({ id, label, to: index ? `/knowledge?tab=${id}` : '/knowledge' })),
  },
  {
    id: 'settings', label: 'nav.settings', icon: iconGearEntry, to: SETTINGS_PATH,
    tabs: [
      { id: 'common', label: 'console.settingsCommon', to: SETTINGS_PATH },
      { id: 'advanced', label: 'console.settingsAdvanced', to: SETTINGS_ADVANCED_PATH },
    ],
  },
  {
    id: 'developer', label: 'nav.developer', icon: iconFlask, to: '/dev',
    tabs: [{ id: 'developer', label: 'nav.developer', to: '/dev' }],
  },
]

export const sectionById = (id: SectionId) => SECTIONS.find((section) => section.id === id)!

export interface ConsolePlace {
  /** Null for a page no entry claims. */
  section: SectionId | null
  /** Null when the page is opened from its entry instead of being one of its tabs. */
  tab: string | null
}

/** What of a route the console's place is read from (a loaded route or one only resolved). */
export type RouteLike = { name?: RouteRecordNameGeneric | null; path: string; query: LocationQuery; meta: RouteMeta }

const queryTab = (route: RouteLike, fallback: string) => {
  const tab = route.query.tab
  return typeof tab === 'string' && tab ? tab : fallback
}

export function placeOf(route: RouteLike): ConsolePlace {
  // One page, two entries: the schedule is the familiars', the rest the developer center's.
  if (route.name === 'FamiliarRuntime') {
    const tab = queryTab(route, 'runtime')
    if (tab === FAMILIARS_RUNTIME_TAB) return { section: 'familiars', tab }
    return { section: 'developer', tab: null }
  }
  if (route.name === 'KnowledgeManager') {
    const tab = queryTab(route, KNOWLEDGE_TABS[0].id)
    return { section: 'knowledge', tab: KNOWLEDGE_TABS.some(({ id }) => id === tab) ? tab : KNOWLEDGE_TABS[0].id }
  }
  const section = SECTIONS.find((entry) => entry.id === route.meta.section)
  if (!section) return { section: null, tab: null }
  const tab = section.tabs.find((entry) => !entry.to.includes('?') && entry.to === route.path)
  return { section: section.id, tab: tab?.id ?? null }
}

/**
 * What the content swaps on when it changes: the entry for its tabs (the head and the row of tabs
 * stay while one tab gives way to another), each page of its own for the pages opened from it.
 */
export function pageKeyOf(route: RouteLike) {
  const place = placeOf(route)
  return place.tab ? `${place.section}` : `${place.section ?? '-'}:${route.path}`
}

export const CONSOLE_PLACE: InjectionKey<ComputedRef<ConsolePlace>> = Symbol('console place')

/** Where the page that asks sits, or null outside the console's shell (a test mounting the page alone). */
export function useConsolePlace(): ComputedRef<ConsolePlace> | null {
  return inject(CONSOLE_PLACE, null)
}

/** The page is a tab under its entry's head: its own heading is left out. */
export function useConsoleEmbedded(): ComputedRef<boolean> {
  const place = useConsolePlace()
  return computed(() => !!place?.value.tab)
}

/**
 * What a page puts in its entry's head: the line on where things stand (null: the entry's own),
 * and the place for its buttons (a page teleports them there).
 */
export interface ConsoleHead {
  status: Ref<string | null>
  actions: Ref<HTMLElement | null>
}
export const CONSOLE_HEAD: InjectionKey<ConsoleHead> = Symbol('console head')

/** The head the page is under, or null outside the console's shell (a test mounting the page alone). */
export function useConsoleHead(): ConsoleHead | null {
  return inject(CONSOLE_HEAD, null)
}
