import { defineStore } from 'pinia'
import { ref } from 'vue'
import type { MarketInstallContext, MarketInstallOwner } from './marketInstallTask'
import { forgetHandoff, forgetStoredTask, retainedHandoffs, storedHandoff } from '@/utils/marketInstallRecovery'

export interface PausedMarketTask {
  taskId: string
  context: MarketInstallContext
  owner: MarketInstallOwner
}

interface UpgradeTarget {
  pluginId: string
  marketId: string
  latestVersion: string
  channel: string
}

export function matchesUpgrade(context: MarketInstallContext, target: UpgradeTarget): boolean {
  return context.pluginId === target.pluginId
    && (!context.marketId || context.marketId === target.marketId)
    && context.toVersion === target.latestVersion
    && context.channel === target.channel
}

// The active submission pointer can move to the next plugin. Keep interrupted
// tasks separately, scoped to this window, without any package URLs or tokens.
const key = 'neko_market_paused_tasks'

function readPausedList(): PausedMarketTask[] {
  try {
    const rows = JSON.parse(sessionStorage.getItem(key) || '[]')
    return Array.isArray(rows) ? rows : []
  } catch {
    return []
  }
}

function readTasks(): PausedMarketTask[] {
  const tasks = new Map<string, PausedMarketTask>()
  for (const row of [...readPausedList(), ...retainedHandoffs()]) {
    if (typeof row?.taskId !== 'string' || !/^[\w-]+$/.test(row.taskId)
      || !['panel', 'handoff', 'float'].includes(row.owner)
      || typeof row.context?.pluginId !== 'string' || typeof row.context.name !== 'string'
      || (row.context.marketId != null && typeof row.context.marketId !== 'string')
      || !['install', 'upgrade', 'reinstall', 'override_builtin'].includes(row.context.mode)
      || (row.context.channel != null && !['stable', 'beta'].includes(row.context.channel))
      || (row.context.fromVersion != null && typeof row.context.fromVersion !== 'string')
      || (row.context.toVersion != null && typeof row.context.toVersion !== 'string')) continue
    // Only expose a task for checking. A request id would reassign the active pointer.
    const { taskId, owner, context } = row
    const { pluginId, marketId, name, mode, channel, fromVersion, toVersion } = context
    tasks.set(taskId, { taskId, owner, context: { pluginId, marketId, name, mode, channel, fromVersion, toVersion } })
  }
  return [...tasks.values()]
}

export const usePausedMarketTasks = defineStore('pausedMarketTasks', () => {
  const tasks = ref(readTasks())

  function persist(): boolean {
    try {
      if (tasks.value.length) sessionStorage.setItem(key, JSON.stringify(tasks.value))
      else sessionStorage.removeItem(key)
      return true
    } catch {
      // Recovery remains available in the current page when storage is disabled.
      return false
    }
  }

  function remember(task: PausedMarketTask): boolean {
    if (!tasks.value.some(item => item.taskId === task.taskId)) tasks.value.push(task)
    // Retry persistence even if a previous attempt kept the task only in memory.
    return persist()
  }

  function forget(taskId: string) {
    const index = tasks.value.findIndex(item => item.taskId === taskId)
    if (index < 0) return
    const [removed] = tasks.value.splice(index, 1)
    persist()
    // A quota failure may have left the original recovery data in place.
    if (removed && removed.owner !== 'float') {
      const saved = storedHandoff(removed.owner)
      if (saved?.taskId === taskId) forgetHandoff(saved.requestId, removed.owner)
      for (const retained of retainedHandoffs()) {
        if (retained.taskId === taskId && retained.owner === removed.owner) {
          forgetHandoff(retained.requestId, retained.owner)
        }
      }
      forgetStoredTask(taskId)
    }
  }

  function findTarget(pluginId: string, version: string | null | undefined, channel?: string | null) {
    if (!version) return
    const id = pluginId.replace(/^market-/, '')
    return tasks.value.find(item => item.owner !== 'float'
      && item.context.pluginId.replace(/^market-/, '') === id
      && item.context.toVersion === version
      && (!channel || (item.context.channel || 'stable') === channel))
  }

  function findUpgrade(candidate: UpgradeTarget) {
    return tasks.value.find(item => item.owner === 'float' && matchesUpgrade(item.context, candidate))
  }

  return { tasks, remember, forget, findTarget, findUpgrade }
})
