import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import request from '@/utils/request'
import { takeBackCommission, whatBecameOf } from './console'

vi.mock('@/utils/request', () => ({ default: { request: vi.fn(), get: vi.fn() } }))

const offline = new Error('Network Error')
const asked = () => vi.mocked(request.request)

describe('what became of a request no reply came to', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers(); vi.clearAllMocks() })

  it('is asked for by its number until the host can say', async () => {
    asked().mockRejectedValueOnce(offline).mockResolvedValueOnce({ state: 'going' }).mockResolvedValueOnce({ state: 'taken', stopped: false })
    const answer = whatBecameOf('n-1', 'c-1')
    await vi.runAllTimersAsync()
    expect(await answer).toEqual({ state: 'taken', stopped: false })
    expect(asked()).toHaveBeenCalledTimes(3)
    expect(asked()).toHaveBeenLastCalledWith(expect.objectContaining({ url: '/console/requests/n-1/settle', data: { commission_id: 'c-1' } }))
  })
  it('stays unknown where the host has no answer to that, or cannot be reached for a while', async () => {
    asked().mockRejectedValueOnce({ response: { status: 404 } })
    expect(await whatBecameOf('n-1')).toBeNull()
    expect(asked()).toHaveBeenCalledTimes(1)
    asked().mockClear().mockRejectedValue(offline)
    const answer = whatBecameOf('n-1')
    await vi.runAllTimersAsync()
    expect(await answer).toBeNull()
    expect(asked()).toHaveBeenCalledTimes(4)
  })
})

describe('what is taken back', () => {
  beforeEach(() => { vi.useFakeTimers({ now: 5_000_000 }) })
  afterEach(() => { vi.useRealTimers(); vi.clearAllMocks() })

  it('goes with how late it is here, where it says when that was: the host has a clock of its own', async () => {
    asked().mockResolvedValue({ stopped: true })
    for (const [what, data] of [[{ run: 7, since: 4990 }, { run: 7, since: 4990, now: 5000 }], [{ run: null, since: 4990 }, { run: null, since: 4990, now: 5000 }], [{ run: 7 }, { run: 7 }], [{ run: null }, undefined], [{ entry: 'c:3' }, { entry: 'c:3' }]] as const) {
      await takeBackCommission('c-1', what)
      expect(asked().mock.lastCall![0]).toMatchObject({ url: '/console/commissions/c-1/take-back' })
      expect(asked().mock.lastCall![0]!.data).toEqual(data)
    }
  })
})
