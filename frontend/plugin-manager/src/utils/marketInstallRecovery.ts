import type { MarketInstallContext } from '@/stores/marketInstallTask'

// Only correlation data belongs here. Never persist package URLs or confirmation tokens.
export interface MarketSubmission {
  requestId: string
  taskId?: string
  context: MarketInstallContext
}

const key = 'neko_market_handoff_submission'

export function storedHandoff(): MarketSubmission | null {
  try {
    const value = JSON.parse(localStorage.getItem(key) || 'null')
    const ctx = value?.context
    if (typeof value?.requestId !== 'string' || !/^[a-f0-9]{32}$/.test(value.requestId)
      || (value.taskId !== undefined && (typeof value.taskId !== 'string' || !/^[\w-]+$/.test(value.taskId)))
      || typeof ctx?.pluginId !== 'string' || typeof ctx.name !== 'string'
      || typeof ctx.toVersion !== 'string'
      || !['install', 'upgrade', 'reinstall', 'override_builtin'].includes(ctx.mode)) return null
    return value
  } catch {
    return null
  }
}

export function saveHandoff(submission: MarketSubmission): void {
  try {
    localStorage.setItem(key, JSON.stringify(submission))
  } catch {
    // Tracking in the current window still works with storage disabled.
  }
}

export function forgetHandoff(requestId: string): void {
  try {
    if (storedHandoff()?.requestId === requestId) localStorage.removeItem(key)
  } catch {
    // Storage may have been disabled while polling.
  }
}
