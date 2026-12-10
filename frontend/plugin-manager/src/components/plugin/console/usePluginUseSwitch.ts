/**
 * The switch on an installed plugin's card means "use this plugin": on = start it now and let it
 * start with N.E.K.O from now on; off = stop it now and no longer start it by itself. The server
 * keeps these as two settings, so the switch calls both; when the second call fails the first is
 * undone, and the user is told what state the plugin is left in.
 *
 * Starting goes through the same review as the plugin's own start button (permissions, missing
 * dependencies): turning the switch on is the user's consent to both. A workbench project never
 * starts by itself, so for it the switch only starts and stops.
 */
import { reactive } from 'vue'
import { ElMessage } from 'element-plus'
import { usePluginStore } from '@/stores/plugin'
import { usePluginStartGate } from '@/composables/usePluginStartGate'
import { usePluginConsoleWords } from './words'

export interface SwitchablePlugin {
  id: string
  name: string
  displayName?: string
  source?: string
  autoStart?: boolean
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
    if (!keepsAutoStart(plugin)) {
      ElMessage.success(w('installed.switchedOnOnce', { name }))
      return true
    }
    if (plugin.autoStart !== true) {
      try {
        await pluginStore.setAutoStart(plugin.id, true)
      } catch (error) {
        console.warn('[plugin-switch] auto-start on failed, stopping again', plugin.id, error)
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
    ElMessage.success(w('installed.switchedOn', { name }))
    return true
  }

  async function turnOff(plugin: SwitchablePlugin): Promise<boolean> {
    const name = nameOf(plugin)
    try {
      await pluginStore.stop(plugin.id)
    } catch (error) {
      console.warn('[plugin-switch] stop failed', plugin.id, error)
      ElMessage.error(w('installed.switchOffFailed', { name }))
      return false
    }
    if (keepsAutoStart(plugin) && plugin.autoStart === true) {
      try {
        await pluginStore.setAutoStart(plugin.id, false)
      } catch (error) {
        console.warn('[plugin-switch] auto-start off failed, starting again', plugin.id, error)
        try {
          await pluginStore.start(plugin.id)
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
