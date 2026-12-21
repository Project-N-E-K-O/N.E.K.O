/**
 * The two sides of a plugin's page, and which an address names (`?tab=`). The page used to be tabs:
 * links still name those. What moved away from the page is in pluginRoutes.ts.
 */

/** The plugin's own page (its panel), or what there is to know and set about it. */
export type PluginSide = 'panel' | 'detail'

/** What an address names: a side, and of the details maybe a part. */
export interface PluginPlace { side: PluginSide; section: string | null }

const DETAIL = (section: string | null): PluginPlace => ({ side: 'detail', section })
const PANEL: PluginPlace = { side: 'panel', section: null }
const PLACE_OF_TAB: ReadonlyMap<string, PluginPlace> = new Map([
  // What the page itself writes: the details as they were left.
  ['detail', DETAIL(null)],
  ['panel', PANEL], ['ui', PANEL],
  ['info', DETAIL('intro')], ['guide', DETAIL('guide')], ['config', DETAIL('settings')], ['permissions', DETAIL('permissions')], ['models', DETAIL('models')],
])

/** Null: it names neither, and the page decides. */
export function placeOfTab(tab: unknown): PluginPlace | null {
  return typeof tab === 'string' ? PLACE_OF_TAB.get(tab) ?? null : null
}
