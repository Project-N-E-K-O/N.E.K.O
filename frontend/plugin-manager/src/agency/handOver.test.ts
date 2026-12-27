// @vitest-environment happy-dom
/** What one familiar could not go on with is on its way to another, and the window is loaded anew. */
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { makeFamiliar, settleRequest, whatBecameOf } from '@/api/console'
import type { Settled } from '@/api/console'
import { carryOn, handOver } from './handOver'
import { startCommission } from './journal/client'
import { useAgencyStore } from './store'
import type { Handing } from './store'

vi.mock('./journal/client', () => ({
  getSessions: vi.fn(async () => ({ sessions: [], next: null, cursor: 0 })), getKinds: vi.fn(async () => ({ default: 'builtin', runtimes: [{ name: 'builtin', capabilities: {} }] })),
  startCommission: vi.fn(), openStream: vi.fn(() => ({ close: vi.fn(), last: () => '' })),
}))
vi.mock('@/api/console', async (load) => ({ ...(await load<typeof import('@/api/console')>()), makeFamiliar: vi.fn(), settleRequest: vi.fn(), whatBecameOf: vi.fn() }))

const WORK: Handing = { session: 's-old', kind: 'codex', text: '把总表按重量排一下', workdir: 'D:/搬家', spent: { id: 'acc_spare', at: null, since: 1 } }
const FORM = { name: '接手的', title: '', preset: 'general', duty: '', description: '', rules: '' }
/** Of a page that is gone before it comes. */
const never = () => new Promise<never>(() => {})
const refusal = { response: { status: 409, data: { detail: { code: 'no_room' } } } }
const settle = async () => { for (let at = 0; at < 20; at += 1) await Promise.resolve(); await nextTick() }

let store: ReturnType<typeof useAgencyStore>
/** The page stands, as the shell has it: also as it is loaded anew, with nothing of the one before but what the window kept. */
async function load() {
  store?.stop()
  setActivePinia(createPinia())
  store = useAgencyStore()
  /** Before anything was asked of the host. */
  const underWay = store.handingOver.has('s-old')
  void store.start()
  carryOn(store)
  await settle()
  return underWay
}
const begin = () => { store.handing = WORK; return handOver(store, 's-old', WORK.text, FORM) }
const number = () => vi.mocked(makeFamiliar).mock.calls[0]![0].request!
/** How often one was made, and how often one was given that. */
const times = () => [makeFamiliar, startCommission].map((each) => vi.mocked(each).mock.calls.length)

beforeEach(async () => {
  vi.useFakeTimers()
  vi.clearAllMocks()
  sessionStorage.clear()
  vi.mocked(makeFamiliar).mockResolvedValue({ project: { name: '接手的' }, session_id: 's-new' } as never)
  vi.mocked(startCommission).mockResolvedValue({ commission_id: 'c-new', run: 1 })
  vi.mocked(settleRequest).mockRejectedValue(new Error('nobody asked for that'))
  await load()
})
afterEach(() => { store.stop(); vi.useRealTimers() })

it('is made and given that, each by a number of its own, and is over then', async () => {
  expect(await begin()).toBe('s-new')
  expect(makeFamiliar).toHaveBeenCalledWith({ ...FORM, request: expect.any(String) })
  expect(startCommission).toHaveBeenCalledWith('s-new', WORK.text, expect.any(String))
  expect(vi.mocked(startCommission).mock.calls[0]![2]).not.toBe(number())
  expect([store.handing, store.handingOver.size]).toEqual([null, 0])
  // Nothing of it is left to be gone on with.
  expect([await load(), store.handing]).toEqual([false, null])
  expect(times()).toEqual([1, 1])
})

describe('loaded anew', () => {
  it('as somebody is made for it: the host says who, and that one is given it, once', async () => {
    vi.mocked(makeFamiliar).mockImplementationOnce(never)
    void begin()
    await settle()
    // Made a moment later.
    vi.mocked(settleRequest).mockResolvedValueOnce({ state: 'going' }).mockResolvedValueOnce({ state: 'taken', session_id: 's-new' })
    // It is not to be begun once more meanwhile, from the first moment on.
    expect(await load()).toBe(true)
    expect([times(), store.handingOver.has('s-old')]).toEqual([[1, 0], true])
    await vi.advanceTimersByTimeAsync(4000)
    expect(vi.mocked(settleRequest).mock.calls.map(([request]) => request)).toEqual([number(), number()])
    expect(vi.mocked(startCommission).mock.calls).toEqual([['s-new', WORK.text, expect.any(String)]])
    expect([store.handing, store.handingOver.size]).toEqual([null, 0])
    await load()
    expect(times()).toEqual([1, 1])
  })
  it('before the host heard of it: nobody is made unasked, and what there is to do is there still', async () => {
    vi.mocked(makeFamiliar).mockImplementationOnce(never)
    void begin()
    await settle()
    vi.mocked(settleRequest).mockResolvedValue({ state: 'not_taken' })
    await load()
    expect(times()).toEqual([1, 0])
    expect([store.handing, store.handingOver.size]).toEqual([WORK, 0])
  })
  it('as it is given it: that is asked for once more by the same number, and nobody else is made', async () => {
    vi.mocked(startCommission).mockImplementationOnce(never)
    void begin()
    await settle()
    await load()
    const [first, again] = vi.mocked(startCommission).mock.calls
    expect(again).toEqual(first)
    expect([times(), store.handing, store.handingOver.size]).toEqual([[1, 2], null, 0])
    expect(settleRequest).not.toHaveBeenCalled()
  })
  it('as it is given it, and refused: it waits in the input', async () => {
    vi.mocked(startCommission).mockImplementationOnce(never).mockRejectedValueOnce(refusal)
    void begin()
    await settle()
    await load()
    expect([{ ...store.drafts }, store.handing, store.handingOver.size]).toEqual([{ 's-new': WORK.text }, null, 0])
  })
  it('while the form is filled in: it is still summoned for that', async () => {
    store.handing = WORK
    await nextTick()
    await load()
    expect(store.handing).toEqual(WORK)
  })
  it('with something else kept there: that is left alone', async () => {
    sessionStorage.setItem('neko-agency-handing', '{"session":"s-old"}')
    sessionStorage.setItem('neko-agency-handing-over', '[null,{"session":"s-old","text":"x"},3]')
    expect([await load(), store.handing]).toEqual([false, null])
  })
})

it('no answer came as somebody was made: the host is asked, and that one is given it', async () => {
  const known = async (what: Settled | null) => {
    vi.mocked(makeFamiliar).mockRejectedValueOnce(new Error('timeout'))
    vi.mocked(whatBecameOf).mockResolvedValueOnce(what)
    return begin().catch((failure: Error) => failure.message)
  }
  expect(await known({ state: 'taken', session_id: 's-new' })).toBe('s-new')
  expect(whatBecameOf).toHaveBeenCalledWith(number())
  // Not made, or nobody can say: why is said, and it can be pressed again.
  expect([await known({ state: 'not_taken' }), await known(null)]).toEqual(['timeout', 'timeout'])
  expect([times(), store.handing, store.handingOver.size]).toEqual([[3, 1], WORK, 0])
})
