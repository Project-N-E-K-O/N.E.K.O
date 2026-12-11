/**
 * Where a plugin's own page and its diagnosis page are. A plugin's page used to be tabs: links still
 * name one (`?tab=…`). Some of those are parts of the page now, and some moved to the developer
 * center's diagnosis page.
 */
import type { LocationQuery } from 'vue-router'

/** What the diagnosis page shows, in order. */
export const DIAGNOSE_TABS = ['logs', 'entries', 'metrics', 'manifest', 'info'] as const
export type DiagnoseTab = (typeof DIAGNOSE_TABS)[number]

export function diagnoseLocation(pluginId: string, tab?: DiagnoseTab): { path: string; query: LocationQuery } {
  return { path: `/dev/plugin/${encodeURIComponent(pluginId)}`, query: tab ? { tab } : {} }
}

/** The old tabs of the plugin's page that are the diagnosis page's now. */
const MOVED_TABS: ReadonlyMap<string, DiagnoseTab> = new Map([['logs', 'logs'], ['entries', 'entries'], ['metrics', 'metrics']])

type Place = { name?: unknown; params: Record<string, string | string[]>; query: LocationQuery }

/**
 * Old addresses of what the diagnosis page shows now: a plugin's log (`/logs/<plugin>`; the
 * server's own log stays where it is) and the tabs of the plugin's page that moved. Checked on
 * every navigation, so a link that only changes the query while the plugin's page is open leads
 * there too.
 */
export function diagnoseRedirect(to: Place): true | { path: string; query: LocationQuery } {
  const id = typeof to.params.id === 'string' ? to.params.id : ''
  if (!id) return true
  if (to.name === 'Logs' && id !== '_server') {
    return { ...diagnoseLocation(id), query: { ...to.query, tab: 'logs' } }
  }
  if (to.name === 'PluginDetail') {
    const tab = typeof to.query.tab === 'string' ? MOVED_TABS.get(to.query.tab) : undefined
    if (!tab) return true
    const query = { ...to.query }
    delete query.surface
    return { ...diagnoseLocation(id), query: { ...query, tab } }
  }
  return true
}

/** The old tabs that are parts of the plugin's page now. */
const SECTION_OF_TAB: ReadonlyMap<string, string> = new Map([
  ['info', 'intro'], ['panel', 'panel'], ['ui', 'panel'], ['guide', 'guide'], ['config', 'settings'], ['permissions', 'permissions'], ['models', 'models'],
])

export function sectionOfTab(tab: unknown): string | null {
  return typeof tab === 'string' ? SECTION_OF_TAB.get(tab) ?? null : null
}
