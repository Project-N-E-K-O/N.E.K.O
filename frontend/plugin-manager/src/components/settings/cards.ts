/**
 * Which cards each of the settings' two tabs has, in order, and where what used to be the settings'
 * tabs went: the runtime page's tabs and the MCP page are cards now, and links to them still work.
 */
import type { LocationQuery, RouteLocationRaw } from 'vue-router'

export const SETTINGS_PATH = '/settings'
export const SETTINGS_ADVANCED_PATH = '/settings/advanced'

export const COMMON_CARDS = ['power', 'builtin', 'permissions', 'pushes', 'usage', 'storage', 'changes'] as const
export const ADVANCED_CARDS = ['models', 'context', 'channels', 'remote', 'tools', 'projects', 'mirrors'] as const
export type SettingCardId = (typeof COMMON_CARDS)[number] | (typeof ADVANCED_CARDS)[number]

/** The id of a card's element in the page. A link names the card after its `#`: `/settings#storage`. */
export const cardElementId = (id: SettingCardId) => `set-${id}`

export function cardLocation(id: SettingCardId): { path: string; hash: string } {
  const common = (COMMON_CARDS as readonly string[]).includes(id)
  return { path: common ? SETTINGS_PATH : SETTINGS_ADVANCED_PATH, hash: `#${id}` }
}

/** The runtime page's old tabs (`/familiars/runtime?tab=…`) by the card that has what they held. */
export const OLD_RUNTIME_TABS: Readonly<Record<string, SettingCardId>> = {
  builtin: 'builtin',
  permissions: 'permissions',
  roles: 'models',
  window: 'context',
  channels: 'channels',
  places: 'storage',
  settings: 'changes',
}

/** Where a link to one of those tabs leads now; `true` for a link that is none (the page still holds it). */
export function settingsRedirect(to: { name?: unknown; query: LocationQuery }): true | RouteLocationRaw {
  if (to.name !== 'FamiliarRuntime') return true
  const tab = typeof to.query.tab === 'string' ? to.query.tab : ''
  const card = Object.hasOwn(OLD_RUNTIME_TABS, tab) ? OLD_RUNTIME_TABS[tab] : undefined
  if (!card) return true
  const query = { ...to.query }
  delete query.tab
  return { ...cardLocation(card), query }
}
