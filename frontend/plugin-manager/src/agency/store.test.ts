// @vitest-environment happy-dom
/** What the window holds when answers, what is pushed and what the user does come in any order. */
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import fixture from './fixtures/sessions.json'
import { askEphemeralCommission, tellCommission } from '@/api/console'
import { getJournal, getKinds, getOutline, getSessions, markRead, openStream, startCommission } from './journal/client'
import type { StreamHandlers } from './journal/client'
import type { BriefEntry, SessionList, SessionRow } from './journal/types'
import { useAgencyStore } from './store'

vi.mock('./journal/client', () => ({
  getSessions: vi.fn(), getKinds: vi.fn(async () => ({ default: 'builtin', runtimes: [] })), getOutline: vi.fn(), getJournal: vi.fn(),
  markRead: vi.fn(async () => ({ success: true })), startCommission: vi.fn(async () => ({ commission_id: 'c-new' })), openStream: vi.fn(),
}))
vi.mock('@/api/console', () => ({ tellCommission: vi.fn(async () => ({})), redirectCommission: vi.fn(async () => ({})), askEphemeralCommission: vi.fn(async () => ({})) }))

const row = (id: string, more: Partial<SessionRow> = {}): SessionRow => ({ ...(fixture.sessions[0] as unknown as SessionRow), id, state: 'idle', ask: null, cursor: 5, read_cursor: 5, ...more })
const list = (...sessions: SessionRow[]): SessionList => ({ sessions, next: null })
/** An answer that comes when it is told to. */
function later<T>() {
  let give!: (value: T) => void
  const answer = new Promise<T>((done) => { give = done })
  return { answer, give }
}
const brief = (cursor: number, text: string): BriefEntry => ({ type: 'brief', id: `b${cursor}`, cursor, at: cursor, turn: 't1', commission: 'c1', from: 'user', human: true, text })
const settle = async () => { for (let at = 0; at < 10; at += 1) await Promise.resolve(); await nextTick() }

let pushed: StreamHandlers
let store: ReturnType<typeof useAgencyStore>
beforeEach(() => {
  vi.useFakeTimers()
  sessionStorage.clear()
  setActivePinia(createPinia())
  vi.mocked(openStream).mockImplementation((_session, handlers) => { pushed = handlers; return { close: vi.fn(), last: () => '' } })
  vi.mocked(getSessions).mockResolvedValue(list(row('a'), row('b')))
  vi.mocked(getOutline).mockResolvedValue({ turns: [] })
  vi.mocked(getJournal).mockResolvedValue({ entries: [brief(1, '早先的')], before: null })
  store = useAgencyStore()
})
afterEach(() => { store.stop(); vi.useRealTimers(); vi.clearAllMocks() })

describe('the list', () => {
  it('keeps what was pushed while an older list was on its way: a question, a new one, one that went', async () => {
    await store.start()
    const slow = later<SessionList>()
    vi.mocked(getSessions).mockReturnValueOnce(slow.answer)
    pushed.gap({})
    pushed.sessions({ sessions: [row('a', { state: 'waiting_user', cursor: 9 }), row('c')], gone: ['b'] })
    slow.give(list(row('a', { state: 'working', cursor: 7 }), row('b')))
    await settle()
    expect(store.rowOf('a')!.state).toBe('waiting_user')
    expect(store.rowOf('b')).toBeNull()
    expect(store.rowOf('c')).not.toBeNull()
    // Pushed before it was asked for, a row is what the next list says it is.
    vi.mocked(getSessions).mockResolvedValue(list(row('a', { state: 'idle', cursor: 11 })))
    await store.loadSessions()
    expect(store.sessions.map((each) => [each.id, each.state])).toEqual([['a', 'idle']])
  })

  it('lets an answer that was overtaken by a later one go', async () => {
    const slow = later<SessionList>()
    vi.mocked(getSessions).mockReturnValueOnce(slow.answer).mockResolvedValueOnce(list(row('a', { doing: 'new' })))
    const first = store.loadSessions()
    await store.loadSessions()
    slow.give(list(row('a', { doing: 'old' })))
    await first
    expect(store.rowOf('a')!.doing).toBe('new')
  })

  it('reads those put away to the last page', async () => {
    vi.mocked(getSessions).mockImplementation(async ({ archived, before = 90 } = {}) => {
      expect(archived).toBe(true)
      return { sessions: [row(`old-${before}`)], next: before > 10 ? before - 10 : null }
    })
    await store.loadArchived()
    expect(store.archived.map((each) => each.id)).toEqual(['old-90', 'old-80', 'old-70', 'old-60', 'old-50', 'old-40', 'old-30', 'old-20', 'old-10'])
  })

  it('asks again for those put away when they could not be read, and says so until then', async () => {
    await store.start()
    pushed.open()
    vi.mocked(getSessions).mockRejectedValueOnce(new Error('busy'))
    await store.loadArchived()
    await store.loadSessions()
    // The list of the others is there: that says nothing of these.
    expect(store.failure).toBeNull()
    expect(store.shelfFailure).not.toBeNull()
    vi.mocked(getSessions).mockImplementation(async ({ archived } = {}) => list(row(archived ? 'old' : 'a')))
    await vi.advanceTimersByTimeAsync(3_100)
    expect(store.shelfFailure).toBeNull()
    expect(store.archived.map((each) => each.id)).toEqual(['old'])
  })

  it('tells the host again how far was read when that did not arrive, but not one that takes nothing', async () => {
    vi.mocked(getSessions).mockResolvedValue(list(row('a', { cursor: 20, read_cursor: 5 })))
    await store.start()
    pushed.open()
    vi.mocked(markRead).mockRejectedValueOnce(new Error('gone'))
    store.seen('a', 20)
    await vi.advanceTimersByTimeAsync(1_300)
    expect(markRead).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(3_100)
    expect(vi.mocked(markRead).mock.calls).toEqual([['a', 20], ['a', 20]])
    vi.mocked(markRead).mockClear().mockRejectedValue({ response: { status: 501 } })
    vi.mocked(getSessions).mockResolvedValue(list(row('a', { cursor: 30, read_cursor: 20 })))
    await store.loadSessions()
    store.seen('a', 30)
    await vi.advanceTimersByTimeAsync(10_000)
    expect(markRead).toHaveBeenCalledTimes(1)
  })

  it('has the connection go on from what the list says', async () => {
    vi.mocked(getSessions).mockResolvedValue(list(row('a', { cursor: 41 }), row('b', { cursor: 17 })))
    await store.start()
    expect(vi.mocked(openStream).mock.lastCall![2]).toBe('41')
  })

  it('is asked for again when it could not be read at first, though the connection stands', async () => {
    vi.mocked(getSessions).mockRejectedValueOnce(new Error('starting'))
    vi.mocked(getKinds).mockRejectedValueOnce(new Error('starting'))
    await store.start()
    pushed.open()
    expect(store.failure).not.toBeNull()
    vi.mocked(getKinds).mockClear()
    await vi.advanceTimersByTimeAsync(3_100)
    expect(store.failure).toBeNull()
    expect(store.sessions).toHaveLength(2)
    expect(getKinds).toHaveBeenCalledTimes(1)
    // Once is enough.
    vi.mocked(getSessions).mockClear()
    await vi.advanceTimersByTimeAsync(10_000)
    expect(getSessions).not.toHaveBeenCalled()
  })

  it('stays marked as new until its end was seen, and never goes back in what was read', async () => {
    vi.mocked(getSessions).mockResolvedValue(list(row('a', { unread: true, cursor: 20, read_cursor: 5 })))
    await store.start()
    store.seen('a', 12)
    expect(store.rowOf('a')).toMatchObject({ unread: true, read_cursor: 12 })
    store.seen('a', 8)
    expect(store.rowOf('a')).toMatchObject({ unread: true, read_cursor: 12 })
    store.seen('a', 20)
    expect(store.rowOf('a')).toMatchObject({ unread: false, read_cursor: 20 })
  })

  it('does not take what the list alone came to know for shown', async () => {
    await store.start()
    pushed.open()
    store.show('a')
    await settle()
    // Asked for after what was missed: the list, and only then the journal.
    const slow = later<{ entries: BriefEntry[]; before: null }>()
    vi.mocked(getSessions).mockResolvedValue(list(row('a', { unread: true, cursor: 20 })))
    vi.mocked(getJournal).mockClear().mockReturnValueOnce(slow.answer)
    pushed.gap({})
    await settle()
    expect(store.rowOf('a')!.cursor).toBe(20)
    expect(store.journal!.reached.value).toBeLessThan(20)
    // Missed again while it is on its way: once more after it, and no more.
    pushed.gap({})
    slow.give({ entries: [brief(1, '早先的')], before: null })
    await settle()
    await settle()
    expect(getJournal).toHaveBeenCalledTimes(2)
    expect(store.journal!.reached.value).toBe(20)
  })

  it('has caught up with the list once what was missed was read', async () => {
    await store.start()
    pushed.open()
    store.show('a')
    await settle()
    vi.mocked(getSessions).mockResolvedValue(list(row('a', { unread: true, cursor: 20 })))
    pushed.gap({})
    await settle()
    await settle()
    // Else it would stay marked as new until something else happens.
    expect(store.journal!.reached.value).toBe(20)
  })

  it('asks again when what was missed could not be read', async () => {
    await store.start()
    store.show('a')
    await settle()
    vi.mocked(getJournal).mockRejectedValueOnce(new Error('busy'))
    pushed.gap({})
    await settle()
    vi.mocked(getJournal).mockClear()
    await vi.advanceTimersByTimeAsync(3_100)
    expect(getJournal).toHaveBeenCalledTimes(1)
  })
})

describe('what the user said', () => {
  const shown = () => store.sent.map((each) => each.text)
  beforeEach(async () => {
    await store.start()
    store.show('a')
    await settle()
  })
  it('is there once, also where nothing is pushed and the journal is asked for instead', async () => {
    vi.mocked(getJournal).mockResolvedValue({ entries: [brief(1, '早先的'), brief(8, '排一下')], before: null })
    // `live` is false until the connection stands: what was said is asked for at once.
    await store.say('a', '排一下', 'start')
    await settle()
    expect(startCommission).toHaveBeenCalledWith('a', '排一下')
    expect(shown()).toEqual([])
  })
  it('is not taken for something said earlier in the same words, nor two for one', async () => {
    pushed.open()
    await store.say('a', '早先的', 'start')
    await store.say('a', '早先的', 'start')
    expect(shown()).toEqual(['早先的', '早先的'])
    pushed.item({ session: 'a', entry: brief(8, '早先的') })
    expect(shown()).toEqual(['早先的'])
    pushed.item({ session: 'a', entry: { ...brief(8, '早先的'), human: false } })
    expect(shown()).toEqual(['早先的'])
    pushed.item({ session: 'a', entry: brief(9, '早先的') })
    expect(shown()).toEqual([])
  })
  it('is found when the conversation is opened again, also more than a page further up', async () => {
    pushed.open()
    await store.say('a', '排一下', 'start')
    await store.say('a', '再称一下', 'start')
    store.show('b')
    await settle()
    expect(shown()).toHaveLength(2)
    vi.mocked(getJournal).mockResolvedValue({ entries: [brief(30, '再称一下')], before: 30 })
    store.show('a')
    await settle()
    expect(shown()).toEqual([])
  })
  it('is not taken for what was said before, also while the journal is still on its way', async () => {
    pushed.open()
    const slow = later<{ entries: BriefEntry[]; before: null }>()
    vi.mocked(getJournal).mockReturnValueOnce(slow.answer)
    store.show('b')
    const refused = later<{ commission_id: string }>()
    vi.mocked(startCommission).mockReturnValueOnce(refused.answer)
    const saying = store.say('b', '早先的', 'start')
    slow.give({ entries: [brief(1, '早先的')], before: null })
    await settle()
    expect(shown()).toEqual(['早先的'])
    refused.give({ commission_id: 'c' })
    await saying
  })
  it('counts as said when only the answer to it was lost, and not when it was refused', async () => {
    pushed.open()
    vi.mocked(startCommission).mockRejectedValueOnce(new Error('timeout'))
    vi.mocked(getJournal).mockResolvedValue({ entries: [brief(1, '早先的'), brief(8, '排一下')], before: null })
    await store.say('a', '排一下', 'start')
    await settle()
    expect(shown()).toEqual([])
    vi.mocked(startCommission).mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: 'session_busy' } } } })
    await store.say('a', '再称一下', 'start')
    pushed.item({ session: 'a', entry: brief(9, '再称一下') })
    expect(store.sent.map((each) => [each.text, each.state])).toEqual([['再称一下', 'failed']])
  })
  it('goes once more to whom it was meant for, and back to the input when something else is in hand', async () => {
    pushed.open()
    const hand = (id: string) => pushed.sessions({ sessions: [row('a', { commission: { ...row('a').commission!, id, status: 'working' } })] })
    const refuse = { response: { status: 409 } }
    hand('c-1')
    vi.mocked(tellCommission).mockRejectedValueOnce(refuse)
    await store.say('a', '先搬重的', 'tell')
    store.sayAgain(store.sent[0]!.id)
    await settle()
    expect(vi.mocked(tellCommission).mock.calls).toEqual([['c-1', '先搬重的'], ['c-1', '先搬重的']])
    vi.mocked(tellCommission).mockRejectedValueOnce(refuse)
    await store.say('a', '别碰书', 'tell')
    hand('c-2')
    store.drafts.a = '写了一半'
    store.sayAgain(store.sent.find((each) => each.text === '别碰书')!.id)
    expect(tellCommission).toHaveBeenCalledTimes(3)
    expect(store.drafts.a).toBe('写了一半\n别碰书')
  })
  it('asked beside the work twice in the same words, each answer goes to its own question', async () => {
    const first = later<never>()
    vi.mocked(askEphemeralCommission).mockReturnValueOnce(first.answer as never).mockResolvedValueOnce({ success: true, answer: '还剩 12 箱' } as never)
    const lost = store.say('a', '还剩几箱', 'aside')
    store.aside = null
    await store.say('a', '还剩几箱', 'aside')
    first.give(Promise.reject(new Error('late')) as never)
    await lost
    expect(store.aside).toMatchObject({ state: 'answered', answer: '还剩 12 箱' })
  })
  it('stays where it could not be sent', async () => {
    pushed.open()
    vi.mocked(startCommission).mockRejectedValueOnce({ response: { status: 409 } })
    await store.say('a', '排一下', 'start')
    vi.mocked(getJournal).mockResolvedValue({ entries: [brief(30, '别的')], before: 30 })
    pushed.gap({})
    await settle()
    expect(store.sent.map((each) => each.state)).toEqual(['failed'])
  })
})

it('keeps what was typed and not sent when the window is loaded anew', async () => {
  store.drafts.a = '写了一半'
  store.drafts.b = ''
  await nextTick()
  setActivePinia(createPinia())
  expect({ ...useAgencyStore().drafts }).toEqual({ a: '写了一半' })
})
