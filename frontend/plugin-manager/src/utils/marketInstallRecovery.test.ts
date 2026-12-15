// @vitest-environment happy-dom
import { afterEach, expect, it } from 'vitest'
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
