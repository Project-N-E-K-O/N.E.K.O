/**
 * The card starts a plugin for this session. Users can explicitly opt in to future starts.
 * Turning the switch off also cancels any existing opt-in. The server
 * keeps these as two settings, so the switch calls both; when the second call fails the first is
 * undone, and the user is told what state the plugin is left in.
 *
 * Starting goes through the same review as the plugin's own start button (permissions, missing
 * dependencies). A workbench project never
 * starts by itself, so for it the switch only starts and stops.
 */
import { h, reactive } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { usePluginStore } from '@/stores/plugin'
import { usePluginStartGate } from '@/composables/usePluginStartGate'
import { usePluginConsoleWords } from './words'

export interface SwitchablePlugin {
  id: string
  name: string
  displayName?: string
  source?: string
  status?: string
  autoStart?: boolean
  /** Set to start with N.E.K.O, but the user's approval of that is still awaited (a new install). */
  autostart_pending?: boolean
  /** False when the plugin is turned off (an older stop left that): it does not start with N.E.K.O either. */
  runtime_enabled?: boolean
}

/**
 * Whether the plugin starts with N.E.K.O next time: set to, and nothing holding that back (the
 * approval of a new install still awaited, or the plugin turned off). Turning auto-start on lifts
 * both, so the switch sends it whenever this is not so. A workbench project never starts by itself.
 */
export function startsWithNeko(plugin: SwitchablePlugin): boolean {
  return plugin.autoStart === true
    && plugin.autostart_pending !== true
    && plugin.runtime_enabled !== false
    && plugin.source !== 'project'
}

/**
 * Whether the plugin is in use, as its switch shows it: running now, or starting with N.E.K.O next
 * time (stopped from its menu, or stopped by an error, it is still in use and comes back then).
 */
export function inUse(plugin: SwitchablePlugin): boolean {
  return plugin.status === 'running' || plugin.status === 'standby' || startsWithNeko(plugin)
}

/** Plugins whose switch is under way, shared by every card: a second flip waits for the first. */
const busy = reactive(new Set<string>())

export function usePluginUseSwitch() {
  const pluginStore = usePluginStore()
  const startGate = usePluginStartGate()
  const { w } = usePluginConsoleWords()

  const nameOf = (plugin: SwitchablePlugin) => plugin.displayName || plugin.name || plugin.id
  const keepsAutoStart = (plugin: SwitchablePlugin) => plugin.source !== 'project'

  async function turnOn(plugin: SwitchablePlugin): Promise<boolean> {
    const name = nameOf(plugin)
    // Already running (started from its page): only the "start with N.E.K.O" half is left to do.
    const starts = plugin.status !== 'running'
    let remember = startsWithNeko(plugin)
    if (keepsAutoStart(plugin) && !remember) {
      try {
        await ElMessageBox.confirm(
          h('label', [
            h('input', {
              type: 'checkbox',
              'data-testid': 'plugin-start-remember',
              onChange: (event: Event) => { remember = (event.target as HTMLInputElement).checked },
            }),
            ' ' + w('installed.rememberStart'),
          ]),
          w('installed.confirmStart', { name }),
          { confirmButtonText: w('installed.startNow'), closeOnClickModal: false },
        )
      } catch {
        return false
      }
    }
    if (starts) {
      let started: boolean
      try {
        started = await startGate.startWithReview(plugin.id)
      } catch (error) {
        console.warn('[plugin-switch] start failed', plugin.id, error)
        ElMessage.error(w('installed.switchOnFailed', { name }))
        return false
      }
      // Turned down in the review (permissions, dependencies): nothing was changed.
      if (!started) return false
    }
    // Starting lifts legacy runtime_enabled=false. Do not revive a dormant
    // auto-start preference when the user selected a one-time start.
    // Set to start with N.E.K.O can still be held back (a new install's approval awaited, the plugin
    // turned off): turning the switch on lifts that, so auto-start is sent then too.
    if (keepsAutoStart(plugin) && (remember ? !startsWithNeko(plugin) : plugin.autoStart === true)) {
      try {
        await pluginStore.setAutoStart(plugin.id, remember)
      } catch (error) {
        console.warn('[plugin-switch] auto-start update failed', plugin.id, error)
        if (!starts) {
          ElMessage.error(w('installed.switchOnFailed', { name }))
          return false
        }
        try {
          await pluginStore.stop(plugin.id)
          ElMessage.error(w('installed.switchOnFailed', { name }))
        } catch (undoError) {
          console.warn('[plugin-switch] undoing the start failed', plugin.id, undoError)
          ElMessage.error(w('installed.switchUndoFailed', { name }))
        }
        return false
      }
    }
    ElMessage.success(w(remember ? 'installed.switchedOn' : 'installed.switchedOnOnce', { name }))
    return true
  }

  async function turnOff(plugin: SwitchablePlugin): Promise<boolean> {
    const name = nameOf(plugin)
    // Not running (stopped from its menu, or by an error): only "start with N.E.K.O" is left to undo.
    // A standby plugin also calls stop so the host marks manual stop and suppresses auto-wake.
    const stops = plugin.status === 'running' || plugin.status === 'standby'
    if (stops) {
      try {
        await pluginStore.stop(plugin.id)
      } catch (error) {
        console.warn('[plugin-switch] stop failed', plugin.id, error)
        ElMessage.error(w('installed.switchOffFailed', { name }))
        return false
      }
    }
    if (keepsAutoStart(plugin) && plugin.autoStart === true) {
      try {
        await pluginStore.setAutoStart(plugin.id, false)
      } catch (error) {
        console.warn('[plugin-switch] auto-start off failed', plugin.id, error)
        if (!stops) {
          ElMessage.error(w('installed.switchOffFailed', { name }))
          return false
        }
        try {
          if (!(await startGate.startWithReview(plugin.id))) {
            ElMessage.error(w('installed.switchUndoOffFailed', { name }))
            return false
          }
          ElMessage.error(w('installed.switchOffFailed', { name }))
        } catch (undoError) {
          console.warn('[plugin-switch] undoing the stop failed', plugin.id, undoError)
          ElMessage.error(w('installed.switchUndoOffFailed', { name }))
        }
        return false
      }
    }
    ElMessage.success(w('installed.switchedOff', { name }))
    return true
  }

  /** Flips the plugin to `on`. Resolves to whether it now is where it was asked to be. */
  async function flip(plugin: SwitchablePlugin, on: boolean): Promise<boolean> {
    if (busy.has(plugin.id)) return false
    busy.add(plugin.id)
    try {
      return on ? await turnOn(plugin) : await turnOff(plugin)
    } finally {
      busy.delete(plugin.id)
    }
  }

  return { flip, isBusy: (id: string) => busy.has(id) }
}
