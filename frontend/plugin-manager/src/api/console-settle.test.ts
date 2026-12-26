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
  // (5000: a request that failed is held on to while it is looked whether the server is there, past its own limit.)
  it.each([0, 5000])('is not waited for longer than that where the host is stuck: whoever asks has the user wait (%i more)', async (more) => {
    asked().mockImplementation((what) => new Promise((_said, fail) => { setTimeout(() => fail(offline), (what.timeout ?? 30_000) + more) }))
    const began = Date.now()
    const answer = whatBecameOf('n-1').then((what) => [what, Date.now() - began])
    await vi.runAllTimersAsync()
    const [what, took] = await answer
    expect(what).toBeNull()
    expect(took).toBeLessThanOrEqual(6000)
  })
})

describe('what is taken back', () => {
  afterEach(() => { vi.clearAllMocks() })
  it('goes with the run that is meant, and with what was here as it was taken back, where that is said', async () => {
    asked().mockResolvedValue({ stopped: true })
    for (const [what, data] of [[{ run: 7, seen: 0, own: [] }, { run: 7, seen: 0, own: [] }], [{ run: null, seen: 9, own: ['n-1'] }, { run: null, seen: 9, own: ['n-1'] }], [{ run: 7 }, { run: 7 }], [{ run: null }, undefined], [{ entry: 'c:3' }, { entry: 'c:3' }]] as const) {
      await takeBackCommission('c-1', what as Parameters<typeof takeBackCommission>[1])
      expect(asked().mock.lastCall![0]).toMatchObject({ url: '/console/commissions/c-1/take-back' })
      expect(asked().mock.lastCall![0]!.data).toEqual(data)
    }
  })
})
