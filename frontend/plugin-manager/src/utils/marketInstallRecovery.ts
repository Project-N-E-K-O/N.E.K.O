import type { MarketInstallContext, MarketInstallOwner } from '@/stores/marketInstallTask'

// Only correlation data belongs here. Never persist package URLs or confirmation tokens.
export interface MarketSubmission {
  requestId: string
  taskId?: string
  context: MarketInstallContext
  savedAt?: number
}

/** Completed tasks may be evicted by the host after one hour. */
export function isStoredTaskOld(savedAt: unknown): boolean {
  return typeof savedAt !== 'number' || !(Date.now() - savedAt < 60 * 60 * 1000)
}

export const STORED_TASK_KEY = 'neko_market_install_task'

export function forgetStoredTask(taskId: string | null): void {
  try {
    const saved = JSON.parse(sessionStorage.getItem(STORED_TASK_KEY) || 'null')
    if (saved?.taskId === taskId) sessionStorage.removeItem(STORED_TASK_KEY)
  } catch {
    // Storage may be unavailable.
  }
}

const legacyKey = 'neko_market_handoff_submission'
const pointer = (owner: MarketInstallOwner) => `neko_market_${owner}_pending`
const record = (owner: MarketInstallOwner, id: string) => `${pointer(owner)}:${id}`

function readSubmission(raw: string | null, id: string | null): MarketSubmission | null {
  try {
    const value = JSON.parse(raw || 'null')
    const ctx = value?.context
    if (typeof value?.requestId !== 'string' || !/^[a-f0-9]{32}$/.test(value.requestId)
      || (id && value.requestId !== id)
      || (value.taskId !== undefined && (typeof value.taskId !== 'string' || !/^[\w-]+$/.test(value.taskId)))
      || typeof ctx?.pluginId !== 'string' || typeof ctx.name !== 'string'
      || typeof ctx.toVersion !== 'string'
      || !['install', 'upgrade', 'reinstall', 'override_builtin'].includes(ctx.mode)) return null
    return value
  } catch {
    return null
  }
}

export function storedHandoff(owner: MarketInstallOwner = 'handoff'): MarketSubmission | null {
  try {
    const id = sessionStorage.getItem(pointer(owner))
    const raw = id ? sessionStorage.getItem(record(owner, id))
      : owner === 'handoff' ? localStorage.getItem(legacyKey) : null
    return readSubmission(raw, id)
  } catch {
    return null
  }
}

// A full session store can reject the paused list while leaving the individual
// submission intact. A later install owns the pointer, but not that older task.
export function retainedHandoffs() {
  const retained: Array<MarketSubmission & { owner: MarketInstallOwner; taskId: string }> = []
  try {
    for (let i = 0; i < sessionStorage.length; i++) {
      const key = sessionStorage.key(i)
      if (!key) continue
      for (const owner of ['panel', 'handoff'] as const) {
        const prefix = record(owner, '')
        if (!key.startsWith(prefix)) continue
        const id = key.slice(prefix.length)
        if (!/^[a-f0-9]{32}$/.test(id) || id === sessionStorage.getItem(pointer(owner))) continue
        const saved = readSubmission(sessionStorage.getItem(key), id)
        if (saved?.taskId) retained.push({ owner, requestId: id, taskId: saved.taskId, context: saved.context })
      }
    }
  } catch {
    // Storage may be disabled while the current page is still usable.
  }
  return retained
}

export function saveHandoff(submission: MarketSubmission, owner: MarketInstallOwner = 'handoff'): void {
  try {
    // Match the task store's window lifetime. Reloads retain the correlation,
    // closing a tab never leaves orphaned plugin names in shared storage.
    const saved = owner === 'panel' ? { ...submission, savedAt: submission.savedAt ?? Date.now() } : submission
    sessionStorage.setItem(record(owner, submission.requestId), JSON.stringify(saved))
    sessionStorage.setItem(pointer(owner), submission.requestId)
    if (owner === 'handoff' && JSON.parse(localStorage.getItem(legacyKey) || 'null')?.requestId === submission.requestId) {
      localStorage.removeItem(legacyKey)
    }
  } catch {
    // Tracking in the current window still works with storage disabled.
  }
}

export function forgetHandoff(requestId: string, owner: MarketInstallOwner = 'handoff'): void {
  try {
    sessionStorage.removeItem(record(owner, requestId))
    if (sessionStorage.getItem(pointer(owner)) === requestId) sessionStorage.removeItem(pointer(owner))
    if (owner === 'handoff' && JSON.parse(localStorage.getItem(legacyKey) || 'null')?.requestId === requestId) {
      localStorage.removeItem(legacyKey)
    }
  } catch {
    // Storage may have been disabled while polling.
  }
}
