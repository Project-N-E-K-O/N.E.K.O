import { defineStore } from 'pinia'
import { ref } from 'vue'
import type { MarketInstallContext, MarketInstallOwner } from './marketInstallTask'
import { forgetHandoff, forgetStoredTask, storedHandoff } from '@/utils/marketInstallRecovery'

export interface PausedMarketTask {
  taskId: string
  context: MarketInstallContext
  owner: MarketInstallOwner
}

// The active submission pointer can move to the next plugin. Keep interrupted
// tasks separately, scoped to this window, without any package URLs or tokens.
const key = 'neko_market_paused_tasks'

function readTasks(): PausedMarketTask[] {
  try {
    const rows = JSON.parse(sessionStorage.getItem(key) || '[]')
    if (!Array.isArray(rows)) return []
    const valid: PausedMarketTask[] = rows.filter(row =>
      typeof row?.taskId === 'string' && /^[\w-]+$/.test(row.taskId)
      && ['panel', 'handoff', 'float'].includes(row.owner)
      && typeof row.context?.pluginId === 'string' && typeof row.context.name === 'string'
      && (row.context.marketId == null || typeof row.context.marketId === 'string')
      && ['install', 'upgrade', 'reinstall', 'override_builtin'].includes(row.context.mode)
      && (row.context.channel == null || ['stable', 'beta'].includes(row.context.channel))
      && (row.context.fromVersion == null || typeof row.context.fromVersion === 'string')
      && (row.context.toVersion == null || typeof row.context.toVersion === 'string'))
    return valid.map(({ taskId, owner, context }) => {
      const { pluginId, marketId, name, mode, channel, fromVersion, toVersion } = context
      return { taskId, owner, context: { pluginId, marketId, name, mode, channel, fromVersion, toVersion } }
    })
  } catch {
    return []
  }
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

  function findUpgrade(candidate: { pluginId: string; marketId: string; latestVersion: string; channel: string }) {
    return tasks.value.find(item => item.owner === 'float'
      && item.context.pluginId === candidate.pluginId
      && (!item.context.marketId || item.context.marketId === candidate.marketId)
      && item.context.toVersion === candidate.latestVersion
      && item.context.channel === candidate.channel)
  }

  return { tasks, remember, forget, findTarget, findUpgrade }
})
