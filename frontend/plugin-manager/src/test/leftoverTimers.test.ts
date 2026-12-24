// @vitest-environment happy-dom
import { promisify } from 'node:util'
import { expect, it, vi } from 'vitest'
import { dropLeftoverTimers } from './leftoverTimers'

it('drops the timers a test file left armed, and only those', async () => {
  const late = vi.fn()
  setTimeout(late, 10)
  window.setTimeout(late, 10)
  setInterval(late, 10)

  dropLeftoverTimers()

  const next = vi.fn()
  setTimeout(next, 30)
  await promisify(setTimeout)(60)
  expect(late).not.toHaveBeenCalled()
  expect(next).toHaveBeenCalledOnce()
})

it('drops them while the test still has fake timers on', async () => {
  const late = vi.fn()
  setTimeout(late, 10)
  vi.useFakeTimers()
  dropLeftoverTimers()
  vi.useRealTimers()

  await promisify(setTimeout)(40)
  expect(late).not.toHaveBeenCalled()
})
