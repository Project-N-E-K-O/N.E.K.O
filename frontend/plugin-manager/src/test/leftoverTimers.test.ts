// @vitest-environment happy-dom
import { promisify } from 'node:util'
import { expect, it, vi, type TestContext } from 'vitest'
import { getHooks } from 'vitest/suite'

/**
 * Runs what is to run once this file is over. The file neither imports the setup nor adds a
 * hook of its own, so with the setup taken out of the config nothing runs, and the tests fail.
 */
async function endFile({ task: { file } }: TestContext) {
  for (const hook of getHooks(file).afterAll) await hook(file)
}

it('drops the timers a test file left armed, and only those', async (context) => {
  const late = vi.fn()
  setTimeout(late, 10)
  window.setTimeout(late, 10)
  const ticking = setInterval(late, 10)

  await endFile(context)

  const next = vi.fn()
  setTimeout(next, 30)
  await promisify(setTimeout)(60)
  clearInterval(ticking)
  expect(late).not.toHaveBeenCalled()
  expect(next).toHaveBeenCalledOnce()
})

it('drops them while the file still has fake timers on', async (context) => {
  const late = vi.fn()
  setTimeout(late, 10)
  vi.useFakeTimers()
  await endFile(context)
  vi.useRealTimers()

  await promisify(setTimeout)(40)
  expect(late).not.toHaveBeenCalled()
})
