import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import request from '@/utils/request'
import { whatBecameOf } from './console'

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
