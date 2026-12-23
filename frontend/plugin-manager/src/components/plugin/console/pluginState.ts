/**
 * How a plugin stands, as its card and its own page say it: a dot and a word.
 */
import type { StateKind } from '@/components/console/StateDot.vue'
import { ERROR_STATUSES } from './installedView'
import { inUse, type SwitchablePlugin } from './usePluginUseSwitch'

export function pluginState(
  plugin: SwitchablePlugin,
  w: (key: string) => string,
  options: { hasUpdate?: boolean } = {},
): { kind: StateKind; text: string } {
  const status = plugin.status || 'stopped'
  if (ERROR_STATUSES.has(status)) return { kind: 'error', text: w('installed.state.stopped') }
  if (options.hasUpdate) return { kind: 'update', text: w('installed.filter.update') }
  if (status === 'running') return { kind: 'on', text: w('installed.state.running') }
  if (status === 'standby') return { kind: 'standby', text: w('installed.state.standby') }
  // In use but not running now (stopped from its menu): it comes back with N.E.K.O, so the dot is
  // grey like an unused one's, but its words say "stopped", not "off".
  if (inUse(plugin) && status !== 'loading' && status !== 'pending' && status !== 'dependencies_pending') {
    return { kind: 'off', text: w('installed.state.stopped') }
  }
  if (status === 'loading') return { kind: 'wait', text: w('installed.state.starting') }
  if (status === 'pending') return { kind: 'wait', text: w('installed.state.waiting') }
  if (status === 'dependencies_pending') return { kind: 'wait', text: w('installed.state.deps') }
  return { kind: 'off', text: w('installed.state.off') }
}

/** The host is bringing it up: there is nothing to switch yet. */
export function isStarting(plugin: SwitchablePlugin): boolean {
  return plugin.status === 'loading' || plugin.status === 'pending'
}
