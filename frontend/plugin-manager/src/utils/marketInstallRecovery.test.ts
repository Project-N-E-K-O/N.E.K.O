// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { usePausedMarketTasks } from '@/stores/pausedMarketTasks'
import { forgetHandoff, saveHandoff, storedHandoff } from './marketInstallRecovery'

afterEach(() => {
  localStorage.clear()
  sessionStorage.clear()
})

it('isolates two window pointers and forgets only the matching request', () => {
  const context = { pluginId: '13', name: 'Demo', mode: 'install' as const, toVersion: '1.0.1' }
  const first = { requestId: 'a'.repeat(32), context }
  const second = { requestId: 'b'.repeat(32), context }
  saveHandoff(first)
  const firstWindow = Object.entries(sessionStorage)
  sessionStorage.clear()
  expect(storedHandoff()).toBeNull()
  saveHandoff(second)
  expect(storedHandoff()).toEqual(second)
  forgetHandoff(second.requestId)
  expect(storedHandoff()).toBeNull()
  for (const [key, value] of firstWindow) sessionStorage.setItem(key, value)
  expect(storedHandoff()).toEqual(first)
  saveHandoff(second)
  forgetHandoff(first.requestId)
  expect(storedHandoff()).toEqual(second)
  forgetHandoff(second.requestId)
  expect(sessionStorage.length).toBe(0)
  expect(localStorage.length).toBe(0)
})

it.each(['panel', 'handoff'] as const)('recovers an unindexed %s task after a second submission takes the pointer', owner => {
  const context = { pluginId: '13', name: 'First', mode: 'install' as const, toVersion: '1.0.1' }
  const first = { requestId: 'a'.repeat(32), taskId: 'first', context }
  const second = { requestId: 'b'.repeat(32), taskId: 'second', context: { ...context, pluginId: '14', name: 'Second' } }
  saveHandoff(first, owner)
  setActivePinia(createPinia())
  const paused = usePausedMarketTasks()
  vi.stubGlobal('sessionStorage', { setItem: () => { throw new DOMException('full', 'QuotaExceededError') } })
  try {
    expect(paused.remember({ owner, taskId: first.taskId, context })).toBe(false)
  } finally {
    vi.unstubAllGlobals()
  }
  saveHandoff(second, owner)
  setActivePinia(createPinia())
  expect(storedHandoff(owner)?.taskId).toBe('second')
  expect(usePausedMarketTasks().tasks.map(task => task.taskId)).toEqual(['first'])
  forgetHandoff(second.requestId, owner)
  setActivePinia(createPinia())
  const recovered = usePausedMarketTasks()
  expect(recovered.tasks).toEqual([{ owner, taskId: 'first', context }])
  expect(recovered.tasks[0]).not.toHaveProperty('requestId')
  recovered.forget('first')
  setActivePinia(createPinia())
  expect(usePausedMarketTasks().tasks).toEqual([])
  expect(sessionStorage.length).toBe(0)
})

it('merges duplicate fallback records, ignores malformed ones and leaves the current request intact', () => {
  const context = { pluginId: '13', name: 'First', mode: 'install' as const, toVersion: '1.0.1' }
  const first = { requestId: 'a'.repeat(32), taskId: 'first', context }
  const second = { requestId: 'b'.repeat(32), taskId: 'second', context }
  saveHandoff(first)
  saveHandoff(second)
  sessionStorage.setItem('neko_market_handoff_pending:' + 'c'.repeat(32), '{')
  sessionStorage.setItem('neko_market_handoff_pending:' + 'd'.repeat(32), JSON.stringify({ ...first, taskId: 'wrong-id' }))
  sessionStorage.setItem('neko_market_paused_tasks', JSON.stringify([{ owner: 'handoff', taskId: 'first', context }]))
  setActivePinia(createPinia())
  const paused = usePausedMarketTasks()
  expect(paused.tasks.map(task => task.taskId)).toEqual(['first'])
  paused.forget('first')
  expect(storedHandoff()).toEqual(second)
  setActivePinia(createPinia())
  expect(usePausedMarketTasks().tasks).toEqual([])
})

it('adopts a legacy record without removing another window’s request', () => {
  const context = { pluginId: '13', name: 'Demo', mode: 'install' as const, toVersion: '1.0.1' }
  const legacy = { requestId: 'a'.repeat(32), context }
  localStorage.setItem('neko_market_handoff_submission', JSON.stringify(legacy))
  expect(storedHandoff()).toEqual(legacy)
  saveHandoff({ ...legacy, taskId: 'accepted' })
  expect(localStorage.length).toBe(0)
  const next = { requestId: 'b'.repeat(32), context }
  localStorage.setItem('neko_market_handoff_submission', JSON.stringify(next))
  forgetHandoff(legacy.requestId)
  expect(storedHandoff()).toEqual(next)
})
