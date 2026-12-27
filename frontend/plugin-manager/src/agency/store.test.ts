// @vitest-environment happy-dom
/** What the window holds when answers, what is pushed and what the user does come in any order. */
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import fixture from './fixtures/sessions.json'
import { askEphemeralCommission, getCommissionDetail, getCommissionEvents, redirectCommission, settleRequest, takeBackCommission, tellCommission } from '@/api/console'
import { getChanges, getJournal, getKinds, getOutline, getSessions, openStream, pinSession, startCommission } from './journal/client'
import type { StreamHandlers } from './journal/client'
import type { BriefEntry, SessionList, SessionRow } from './journal/types'
import { deleteOutside, getOutside, getOutsideSession, openOutside } from './outside/client'
import { useOutsideStore } from './outside/store'
import { useAgencyStore } from './store'

vi.mock('./journal/client', () => ({
  getSessions: vi.fn(), getKinds: vi.fn(async () => ({ default: 'builtin', runtimes: [{ name: 'builtin', capabilities: {} }] })), getOutline: vi.fn(), getJournal: vi.fn(), getChanges: vi.fn(),
  pinSession: vi.fn(), markRead: vi.fn(async () => ({ success: true })), startCommission: vi.fn(async () => ({ commission_id: 'c-new' })), openStream: vi.fn(),
}))
vi.mock('./outside/client', () => ({ getOutside: vi.fn(), getOutsideSession: vi.fn(), openOutside: vi.fn(), deleteOutside: vi.fn() }))
vi.mock('@/api/console', () => ({
  consoleErrorCode: (reason: { response?: { data?: { detail?: { code?: string } } } }) => reason.response?.data?.detail?.code ?? null,
  getCommissionDetail: vi.fn(), getCommissionEvents: vi.fn(),
  takeBackCommission: vi.fn(async () => ({})), tellCommission: vi.fn(async () => ({})), redirectCommission: vi.fn(async () => ({})), askEphemeralCommission: vi.fn(async () => ({})),
  // A host that has no answer to that, unless a test says otherwise.
  settleRequest: vi.fn(async () => { throw { response: { status: 404 } } }) }))

const row = (id: string, more: Partial<SessionRow> = {}): SessionRow => ({ ...(fixture.sessions[0] as unknown as SessionRow), id, state: 'idle', ask: null, cursor: 5, read_cursor: 5, rev: more.cursor ?? 5, ...more })
/** A list as new as its newest row, unless the test says otherwise. */
const list = (...sessions: SessionRow[]): SessionList => ({ sessions, next: null, cursor: Math.max(0, ...sessions.map((each) => each.rev)) })
/** An answer that comes when it is told to. */
function later<T>() {
  let give!: (value: T) => void
  let fail!: (reason: unknown) => void
  const answer = new Promise<T>((done, no) => { give = done; fail = no })
  return { answer, give, fail }
}
const brief = (cursor: number, text: string): BriefEntry => ({ type: 'brief', id: `b${cursor}`, cursor, rev: cursor, at: cursor, turn: 't1', commission: 'c1', from: 'user', human: true, text })
/** What this page had as the user took something back, as the host is told. */
const had = { seen: expect.any(Number), own: expect.any(Array) }
const settle = async () => { for (let at = 0; at < 10; at += 1) await Promise.resolve(); await nextTick() }

let pushed: StreamHandlers
/** The number of the last event that was pushed. */
let heard = ''
let store: ReturnType<typeof useAgencyStore>
beforeEach(() => {
  vi.useFakeTimers()
  sessionStorage.clear()
  heard = ''
  setActivePinia(createPinia())
  vi.mocked(openStream).mockImplementation((_session, handlers) => { pushed = handlers; return { close: vi.fn(), last: () => heard } })
  vi.mocked(getSessions).mockResolvedValue(list(row('a'), row('b')))
  vi.mocked(getOutline).mockResolvedValue({ turns: [], between: [], cursor: 0 })
  vi.mocked(getJournal).mockResolvedValue({ entries: [brief(1, '早先的')], before: null })
  vi.mocked(getChanges).mockResolvedValue({ entries: [], next: null })
  store = useAgencyStore()
})
afterEach(() => { store.stop(); vi.useRealTimers(); vi.clearAllMocks() })

describe('where the user asked to be taken', () => {
  it('is let go of with the conversation it is in, and with no other', async () => {
    await store.start()
    store.wanted = { session: 'b', turn: 't', entry: 'e' }
    store.show('b')
    expect(store.wanted).not.toBeNull()
    store.show(null)
    expect(store.wanted).toBeNull()
  })
})

describe('one that is wanted at the top', () => {
  /** As the host answers: with its row, by then. */
  const stands = (id: string, rev: number, pinned_at: number | null, more: Partial<SessionRow> = {}) => ({ success: true, session: row(id, { rev, pinned_at, ...more }) })
  const top = (id: string) => store.listed.find((each) => each.id === id)?.pinned_at ?? null
  it('is there at once, and is not where the host did not take it', async () => {
    await store.start()
    // (While the connection does not stand, the list is asked for with it.)
    pushed.open()
    const answer = later<ReturnType<typeof stands>>()
    vi.mocked(pinSession).mockReturnValueOnce(answer.answer)
    const mine = store.pin('a', true)
    expect([top('a'), store.rowOf('a')?.pinned_at]).toEqual([expect.any(Number), expect.any(Number)])
    // What the rows say is the host's word alone.
    expect(store.rows.get('a')?.pinned_at).toBeFalsy()
    answer.give(stands('a', 6, 7))
    await mine
    expect([top('a'), store.rows.get('a')?.pinned_at]).toEqual([7, 7])
    expect(pinSession).toHaveBeenCalledWith('a', true)
    // Told anew on the way of a refusal, it is as the host says.
    vi.mocked(pinSession).mockImplementationOnce(async () => {
      pushed.sessions({ sessions: [row('b', { rev: 9, name: 'later' })] })
      throw new Error('no')
    })
    await expect(store.pin('b', true)).rejects.toThrow('no')
    expect([top('b'), store.rowOf('b')?.name]).toEqual([null, 'later'])
  })
  it('is as the user chose last, or as the host has it where that did not take it', async () => {
    await store.start()
    pushed.open()
    const answers: { on: boolean; give: (rev: number) => void; refuse: () => void }[] = []
    vi.mocked(pinSession).mockImplementation((id, on) => new Promise((give, refuse) => {
      answers.push({ on, give: (rev) => give(stands(id, rev, on ? rev : null)), refuse: () => refuse(new Error('no')) })
    }))
    const both = () => Promise.allSettled([store.pin('a', true), store.pin('a', false)])
    // One after the other: the second is not asked for before the first is answered.
    let asked = both()
    await settle()
    expect([top('a'), answers.map((each) => each.on)]).toEqual([null, [true]])
    answers[0]!.give(10)
    await settle()
    expect([top('a'), answers.map((each) => each.on)]).toEqual([null, [true, false]])
    answers[1]!.give(11)
    await asked
    expect(top('a')).toBeNull()
    // Neither was taken: as before the first. What was read meanwhile stays so.
    asked = both()
    await settle()
    store.seen('a', 9)
    answers[2]!.refuse()
    await settle()
    answers[3]!.refuse()
    // Of the first nothing is said: they chose anew since.
    expect((await asked).map((each) => each.status)).toEqual(['fulfilled', 'rejected'])
    expect([top('a'), store.rowOf('a')?.read_cursor]).toEqual([null, 9])
    // Only the first was.
    asked = both()
    await settle()
    answers[4]!.give(12)
    await settle()
    answers[5]!.refuse()
    await asked
    expect(top('a')).toBe(12)
  })
  it('is as the newest that was told of it says, whichever way that came', async () => {
    await store.start()
    pushed.open()
    // Another window had it otherwise since, and that was told before the answer came.
    vi.mocked(pinSession).mockImplementationOnce(async (id) => { pushed.sessions({ sessions: [row(id, { rev: 21, pinned_at: null })] }); return stands(id, 20, 7) })
    await store.pin('a', true)
    expect(top('a')).toBeNull()
    // Told before it, it is as the answer says: also since when, where another window had put it there already.
    vi.mocked(pinSession).mockImplementationOnce(async (id) => { pushed.sessions({ sessions: [row(id, { rev: 22, name: 'before' })] }); return stands(id, 23, 5) })
    await store.pin('a', true)
    expect(top('a')).toBe(5)
    pushed.sessions({ sessions: [row('a', { rev: 22, pinned_at: null })] })
    expect(top('a')).toBe(5)
    pushed.sessions({ sessions: [row('a', { rev: 24, pinned_at: null })] })
    expect(top('a')).toBeNull()
  })
  it('is not taken away by a list from before it, and does not bring back who is gone', async () => {
    await store.start()
    pushed.open()
    // Out of use for long, it is in no list but for being wanted at the top. One was made before that, and comes after it.
    const early = later<SessionList>()
    vi.mocked(getSessions).mockReturnValueOnce(early.answer)
    const reading = store.loadSessions()
    vi.mocked(pinSession).mockResolvedValueOnce(stands('b', 30, 7, { archived: true }))
    await store.pin('b', true)
    early.give({ ...list(row('a')), cursor: 29 })
    await reading
    expect(top('b')).toBe(7)
    // The same the other way round.
    vi.mocked(getSessions).mockResolvedValueOnce({ ...list(row('a')), cursor: 31 })
    vi.mocked(pinSession).mockImplementationOnce(async () => { await store.loadSessions(); return stands('b', 32, 8, { archived: true }) })
    await store.pin('b', true)
    expect(top('b')).toBe(8)
    vi.mocked(pinSession).mockImplementationOnce(async () => { heard = '34'; pushed.sessions({ sessions: [], gone: ['b'] }); return stands('b', 33, 9) })
    await store.pin('b', true)
    expect(store.rows.has('b')).toBe(false)
    // Or it went on in another session, and there is no row of it.
    vi.mocked(pinSession).mockResolvedValueOnce({ success: true, session: null })
    await store.pin('b', false)
    expect(store.rows.has('b')).toBe(false)
  })
  it('is listed also once it was put away for being out of use, and not otherwise', async () => {
    vi.mocked(getSessions).mockResolvedValue(list(row('a', { archived: true, pinned_at: 3 }), row('b', { archived: true }), row('c')))
    await store.start()
    expect(store.listed.map((each) => each.id)).toEqual(['a', 'c'])
    expect(store.sessions.map((each) => each.id)).toEqual(['c'])
  })
})

describe('of how many sign-ins there are', () => {
  it('is asked again as the window is come back to, and once the connection stands again: accounts are looked after elsewhere too', async () => {
    const count = (many: number) => vi.mocked(getKinds).mockResolvedValue({ default: 'builtin', runtimes: [{ name: 'codex', installed: true, default: false, capabilities: {} as never, last_error: null, accounts: { count: many } }] })
    count(1)
    await store.start()
    expect(store.several.has('codex')).toBe(false)
    count(2)
    window.dispatchEvent(new Event('focus'))
    await settle()
    expect(store.several.has('codex')).toBe(true)
    // An answer from before does not take the place of a later one.
    const slow = later<Awaited<ReturnType<typeof getKinds>>>()
    vi.mocked(getKinds).mockReturnValueOnce(slow.answer)
    window.dispatchEvent(new Event('focus'))
    await store.loadKinds()
    slow.give({ default: 'builtin', runtimes: [{ name: 'codex', installed: true, default: false, capabilities: {} as never, last_error: null, accounts: { count: 1 } }] })
    await settle()
    expect(store.several.has('codex')).toBe(true)
    // Where the later one comes to nothing, it is all there is.
    const first = later<Awaited<ReturnType<typeof getKinds>>>()
    vi.mocked(getKinds).mockReturnValueOnce(first.answer).mockRejectedValueOnce(new Error('gone'))
    const read = store.loadKinds()
    window.dispatchEvent(new Event('focus'))
    await settle()
    first.give({ default: 'builtin', runtimes: [{ name: 'opencode', installed: true, default: false, capabilities: {} as never, last_error: null, accounts: { count: 2 } }] })
    expect(await read).toBe(true)
    expect(store.several.has('opencode')).toBe(true)
    store.stop()
    vi.mocked(getKinds).mockClear()
    window.dispatchEvent(new Event('focus'))
    expect(getKinds).not.toHaveBeenCalled()
  })
})

describe('the list', () => {
  it('goes by how new each row is, whatever comes first: a question, a new one, one that was put away', async () => {
    await store.start()
    const slow = later<SessionList>()
    vi.mocked(getSessions).mockReturnValueOnce(slow.answer)
    pushed.gap({})
    pushed.sessions({ sessions: [row('a', { state: 'waiting_user', cursor: 9 }), row('c', { cursor: 10 }), row('b', { archived: true, rev: 11 })] })
    slow.give(list(row('a', { state: 'working', cursor: 7 }), row('b')))
    await settle()
    expect(store.sessions.map((each) => [each.id, each.state])).toEqual([['a', 'waiting_user'], ['c', 'idle']])
    // Newer than all that, a list says how it is.
    vi.mocked(getSessions).mockResolvedValue({ ...list(row('a', { state: 'idle', cursor: 12 })), cursor: 20 })
    await store.loadSessions()
    expect(store.sessions.map((each) => [each.id, each.state])).toEqual([['a', 'idle']])
  })

  it('lets an answer that was overtaken by a later one go', async () => {
    const slow = later<SessionList>()
    vi.mocked(getSessions).mockReturnValueOnce(slow.answer).mockResolvedValueOnce(list(row('a', { doing: 'new', cursor: 9 })))
    const first = store.loadSessions()
    await store.loadSessions()
    slow.give(list(row('a', { doing: 'old', cursor: 8 })))
    await first
    expect(store.rowOf('a')!.doing).toBe('new')
  })

  it('brings nobody back who was put away or is gone since: a list from before that is let go, and asked for anew', async () => {
    await store.start()
    const slow = later<SessionList>()
    vi.mocked(getSessions).mockReturnValueOnce(slow.answer).mockResolvedValueOnce({ ...list(row('a')), cursor: 9 })
    const first = store.loadSessions()
    pushed.sessions({ sessions: [row('b', { archived: true, rev: 9 })] })
    await store.loadSessions()
    slow.give(list(row('a'), row('b')))
    await first
    expect(store.sessions.map((each) => each.id)).toEqual(['a'])

    const late = later<SessionList>()
    vi.mocked(getSessions).mockReturnValueOnce(late.answer).mockResolvedValue({ ...list(row('c')), cursor: 12 })
    pushed.gap({})
    heard = '12'
    pushed.sessions({ sessions: [], gone: ['a'] })
    late.give({ ...list(row('a'), row('c')), cursor: 11 })
    await settle()
    expect(store.rowOf('a')).toBeNull()
    // What else was new in it is not lost.
    await vi.advanceTimersByTimeAsync(3_100)
    expect(store.sessions.map((each) => each.id)).toEqual(['c'])
  })

  it('takes nobody for gone who may have moved from one page to another while they were read', async () => {
    await store.start()
    // `b` became active between the two pages: it stands on the first by now, which was read already.
    const pages = (last: number) => vi.mocked(getSessions).mockImplementation(async ({ before } = {}) => (before === undefined
      ? { sessions: [row('a')], next: 50, cursor: 20 }
      : { sessions: [row('c')], next: null, cursor: last }))
    pages(21)
    pushed.open()
    pushed.gap({})
    await settle()
    expect(store.sessions.map((each) => each.id).sort()).toEqual(['a', 'b', 'c'])
    // Whether it is gone the next reading tells, which comes by itself.
    pages(20)
    await vi.advanceTimersByTimeAsync(3_100)
    expect(store.sessions.map((each) => each.id).sort()).toEqual(['a', 'c'])
    // Also where the list alone was asked for.
    pushed.sessions({ sessions: [row('d', { cursor: 19 })] })
    pages(21)
    await store.loadSessions()
    expect(store.rowOf('d')).not.toBeNull()
    pages(20)
    await vi.advanceTimersByTimeAsync(3_100)
    expect(store.rowOf('d')).toBeNull()
    // Nobody is missing: however much goes on meanwhile, once is enough.
    pages(21)
    pushed.gap({})
    await settle()
    vi.mocked(getSessions).mockClear()
    await vi.advanceTimersByTimeAsync(10_000)
    expect(getSessions).not.toHaveBeenCalled()
  })

  it('reads those put away to the last page', async () => {
    vi.mocked(getSessions).mockImplementation(async ({ archived, before = 90 } = {}) => {
      expect(archived).toBe(true)
      return { sessions: [row(`old-${before}`)], next: before > 10 ? before - 10 : null, cursor: 1 }
    })
    await store.loadArchived()
    expect(store.archived.map((each) => each.id)).toEqual(['old-90', 'old-80', 'old-70', 'old-60', 'old-50', 'old-40', 'old-30', 'old-20', 'old-10'])
  })

  it('says that those put away could not be read, and goes on saying it when the others are there', async () => {
    await store.start()
    vi.mocked(getSessions).mockRejectedValueOnce(new Error('busy'))
    await store.loadArchived()
    await store.loadSessions()
    expect(store.failure).toBeNull()
    expect(store.shelfFailure).not.toBeNull()
    await store.loadArchived()
    expect(store.shelfFailure).toBeNull()
  })

  it('has the connection go on from where the list ends, and reads the conversation after it', async () => {
    const order: string[] = []
    vi.mocked(getSessions).mockImplementation(async () => { order.push('list'); return { ...list(row('a')), cursor: 41 } })
    vi.mocked(getJournal).mockImplementation(async () => { order.push('journal'); return { entries: [], before: null } })
    store.show('a')
    await store.start()
    expect(vi.mocked(openStream).mock.calls).toEqual([['a', expect.anything(), '41', true]])
    expect(order).toEqual(['list', 'journal'])
  })

  it('is asked for again when it could not be read at first, though the connection stands', async () => {
    vi.mocked(getSessions).mockRejectedValueOnce(new Error('starting'))
    vi.mocked(getKinds).mockRejectedValueOnce(new Error('starting'))
    await store.start()
    pushed.open()
    expect(store.failure).not.toBeNull()
    vi.mocked(getKinds).mockClear().mockResolvedValue({ default: 'builtin', runtimes: [{ name: 'dsh', capabilities: { redirect: false } }] } as never)
    expect(store.abilitiesOf('dsh')).toBeNull()
    expect(store.abilitiesOf('builtin')).toMatchObject({ redirect: true })
    await vi.advanceTimersByTimeAsync(3_100)
    expect(store.abilitiesOf('dsh')).toEqual({ redirect: false })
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
    // The host has not heard of it yet.
    pushed.sessions({ sessions: [row('a', { unread: true, cursor: 20, read_cursor: 5, doing: 'again' })] })
    expect(store.rowOf('a')).toMatchObject({ doing: 'again', unread: true, read_cursor: 12 })
    store.seen('a', 20)
    expect(store.rowOf('a')).toMatchObject({ unread: false, read_cursor: 20 })
    pushed.sessions({ sessions: [row('a', { unread: true, cursor: 20, read_cursor: 12 })] })
    expect(store.rowOf('a')).toMatchObject({ unread: false, read_cursor: 20 })
  })

  it('goes on trying when an answer that was asked for earlier comes after one that failed', async () => {
    await store.start()
    store.show('a')
    await settle()
    const slow = later<SessionList>()
    vi.mocked(getSessions).mockReturnValueOnce(slow.answer)
    pushed.gap({})
    vi.mocked(getChanges).mockRejectedValueOnce(new Error('busy'))
    pushed.gap({})
    await settle()
    slow.give(list(row('a'), row('b')))
    await settle()
    vi.mocked(getChanges).mockClear()
    await vi.advanceTimersByTimeAsync(3_100)
    expect(getChanges).toHaveBeenCalledTimes(1)
    // Read, once is enough.
    await vi.advanceTimersByTimeAsync(10_000)
    expect(getChanges).toHaveBeenCalledTimes(1)
  })

  it('asks what changed after something was missed, or the connection was lost for longer than a moment', async () => {
    store.show('a')
    await store.start()
    pushed.open()
    pushed.gap({})
    await settle()
    expect(getChanges).toHaveBeenCalledTimes(1)
    pushed.lost()
    await vi.advanceTimersByTimeAsync(1_000)
    // Back before long, what came meanwhile is sent again.
    pushed.open()
    await settle()
    expect(getChanges).toHaveBeenCalledTimes(1)
    pushed.lost()
    await vi.advanceTimersByTimeAsync(3_000)
    vi.mocked(getChanges).mockClear()
    pushed.open()
    await settle()
    expect(getChanges).toHaveBeenCalledTimes(1)
    expect(getJournal).toHaveBeenCalledTimes(1)
  })

  it('asks again for a conversation that could not be read when it was opened, as long as it is shown', async () => {
    await store.start()
    pushed.open()
    vi.mocked(getJournal).mockRejectedValueOnce(new Error('busy'))
    store.show('a')
    await settle()
    expect(store.journal!.failed.value).not.toBeNull()
    await vi.advanceTimersByTimeAsync(3_100)
    expect(store.journal!.failed.value).toBeNull()
    expect(store.journal!.ready.value).toBe(true)
    // Left before that was known, there is nothing to ask for.
    const slow = later<never>()
    vi.mocked(getJournal).mockReturnValueOnce(slow.answer)
    store.show('b')
    store.show('a')
    await settle()
    vi.mocked(getSessions).mockClear()
    slow.fail(new Error('busy'))
    await vi.advanceTimersByTimeAsync(3_100)
    expect(getSessions).not.toHaveBeenCalled()
  })

  it('asks again when what was missed could not be read', async () => {
    await store.start()
    store.show('a')
    await settle()
    vi.mocked(getChanges).mockRejectedValueOnce(new Error('busy'))
    pushed.gap({})
    await settle()
    vi.mocked(getChanges).mockClear()
    await vi.advanceTimersByTimeAsync(3_100)
    expect(getChanges).toHaveBeenCalledTimes(1)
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
    vi.mocked(getChanges).mockResolvedValue({ entries: [brief(8, '排一下')], next: null })
    vi.mocked(startCommission).mockResolvedValueOnce({ commission_id: 'c1' })
    // `live` is false until the connection stands: what was said is asked for at once.
    await store.say('a', '排一下', 'start')
    await settle()
    expect(startCommission).toHaveBeenCalledWith('a', '排一下', expect.any(String))
    expect(shown()).toEqual([])
  })
  it('is not taken for what is carried along from an earlier one in the same words', async () => {
    vi.mocked(startCommission).mockResolvedValueOnce({ commission_id: 'c1' })
    await store.say('a', '排一下', 'start')
    const at = store.journal!.last.value
    store.journal!.put({ ...brief(at + 1, '排一下'), earlier: true })
    await store.say('a', '再说一句', 'tell')
    expect(store.sent.map((each) => each.text)).toContain('排一下')
    store.journal!.put(brief(at + 2, '排一下'))
    vi.mocked(tellCommission).mockResolvedValueOnce({ success: true })
    await store.say('a', '还有一句', 'tell')
    expect(store.sent.map((each) => each.text)).not.toContain('排一下')
  })
  it('is not taken for something said earlier in the same words, nor two for one', async () => {
    pushed.open()
    vi.mocked(startCommission).mockResolvedValueOnce({ commission_id: 'c8' }).mockResolvedValueOnce({ commission_id: 'c9' })
    await store.say('a', '早先的', 'start')
    await store.say('a', '早先的', 'start')
    expect(shown()).toEqual(['早先的', '早先的'])
    pushed.item({ session: 'a', entry: { ...brief(8, '早先的'), commission: 'c8' } })
    expect(shown()).toEqual(['早先的'])
    pushed.item({ session: 'a', entry: { ...brief(8, '早先的'), commission: 'c8', rev: 10, human: false } })
    expect(shown()).toEqual(['早先的'])
    pushed.item({ session: 'a', entry: { ...brief(9, '早先的'), commission: 'c9' } })
    expect(shown()).toEqual([])
    // Nor where the host has not answered yet, and it goes by the words.
    const replies = [later<{ commission_id: string }>(), later<{ commission_id: string }>()]
    for (const { answer } of replies) vi.mocked(startCommission).mockReturnValueOnce(answer)
    const saying = replies.map(() => store.say('a', '早先的', 'start'))
    pushed.item({ session: 'a', entry: brief(11, '早先的') })
    expect(shown()).toEqual(['早先的'])
    pushed.item({ session: 'a', entry: brief(12, '早先的') })
    expect(shown()).toEqual([])
    for (const { give } of replies) give({ commission_id: 'c1' })
    await Promise.all(saying)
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
  it('that could not be sent goes back to the input, behind what is there', async () => {
    vi.mocked(tellCommission).mockRejectedValueOnce({ response: { status: 409 } })
    await store.say('a', '别碰书', 'tell')
    store.drafts.a = '写了一半'
    store.takeBack(store.sent[0]!.id)
    expect(tellCommission).toHaveBeenCalledTimes(1)
    expect(store.drafts.a).toBe('写了一半\n别碰书')
    expect(store.sent).toEqual([])
  })
  describe('taken back', () => {
    const inHand = (id: string, run = 7) => row('a', { state: 'working', rev: 40, commission: { ...(fixture.sessions[0] as unknown as SessionRow).commission!, id, status: 'working', run } })
    const lost = { response: { status: 502 } }
    beforeEach(() => { pushed.open() })
    it('while its reply is on its way, is stopped as soon as that says what it became, the run of it that is under way', async () => {
      const reply = later<{ commission_id: string }>()
      vi.mocked(startCommission).mockReturnValueOnce(reply.answer)
      const saying = store.say('a', '排一下', 'start')
      store.takeBack(store.sent[0]!.id)
      expect(store.drafts.a).toBe('排一下')
      pushed.sessions({ sessions: [inHand('c-new')] })
      reply.give({ commission_id: 'c-new' })
      await saying
      await settle()
      expect(vi.mocked(takeBackCommission).mock.calls).toEqual([['c-new', { run: 7, ...had }]])
      expect(store.sent).toEqual([])
    })
    it('and gone on with in another window by the time its reply comes, it is not that which is stopped', async () => {
      const reply = later<{ commission_id: string; run: number }>()
      vi.mocked(startCommission).mockReturnValueOnce(reply.answer)
      const saying = store.say('a', '排一下', 'start')
      store.takeBack(store.sent[0]!.id)
      pushed.sessions({ sessions: [inHand('c-new', 9)] })
      reply.give({ commission_id: 'c-new', run: 7 })
      await saying
      await settle()
      expect(vi.mocked(takeBackCommission).mock.calls).toEqual([['c-new', { run: 7, ...had }]])
      // The same where it was heard of, and is taken back after that.
      vi.mocked(startCommission).mockResolvedValueOnce({ commission_id: 'c-new', run: 8 })
      await store.say('a', '再排一下', 'start')
      store.takeBack(store.sent[0]!.id)
      await settle()
      expect(vi.mocked(takeBackCommission).mock.lastCall).toEqual(['c-new', { run: 8, ...had }])
    })
    it('is asked for in the list where nothing was pushed of it yet, and stopped as it is where that has nothing', async () => {
      for (const [made, listed, run] of [['c-new', inHand('c-new', 9), 9], ['c-other', row('a', { rev: 41 }), null]] as const) {
        vi.mocked(takeBackCommission).mockClear()
        vi.mocked(startCommission).mockResolvedValueOnce({ commission_id: made })
        vi.mocked(getSessions).mockResolvedValue(list(listed, row('b')))
        await store.say('a', '排一下', 'start')
        store.takeBack(store.sent.at(-1)!.id)
        await settle()
        expect(vi.mocked(takeBackCommission).mock.calls).toEqual([[made, { run, ...had }]])
      }
    })
    it('is stopped once it turns up, where the reply was lost and nobody could say', async () => {
      vi.mocked(startCommission).mockRejectedValueOnce(lost)
      await store.say('a', '排一下', 'start')
      expect(store.sent.map((each) => each.state)).toEqual(['failed'])
      store.takeBack(store.sent[0]!.id)
      await settle()
      expect(takeBackCommission).not.toHaveBeenCalled()
      pushed.sessions({ sessions: [inHand('c1')] })
      // The same from elsewhere, which has no number of ours, is not it.
      pushed.item({ session: 'a', entry: brief(30, '排一下') })
      await settle()
      expect(takeBackCommission).not.toHaveBeenCalled()
      pushed.item({ session: 'a', entry: { ...brief(31, '排一下'), request: store.sent[0]!.request } })
      await settle()
      expect(vi.mocked(takeBackCommission).mock.calls).toEqual([['c1', { run: 7, ...had }]])
      expect(store.sent).toEqual([])
    })
    it('has nothing to be stopped where the host said no, whenever that is', async () => {
      const no = { response: { status: 409, data: { detail: { code: 'too_long' } } } }
      vi.mocked(startCommission).mockRejectedValueOnce(no)
      await store.say('a', '排一下', 'start')
      store.takeBack(store.sent[0]!.id)
      const reply = later<never>()
      vi.mocked(startCommission).mockReturnValueOnce(reply.answer)
      const saying = store.say('a', '排一下', 'start')
      store.takeBack(store.sent[0]!.id)
      reply.fail(no)
      await saying
      expect(store.sent).toEqual([])
      pushed.item({ session: 'a', entry: brief(30, '排一下') })
      await settle()
      expect(takeBackCommission).not.toHaveBeenCalled()
    })
    it('and said again in the same words, it is not what is said now that is stopped', async () => {
      vi.mocked(startCommission).mockRejectedValueOnce(lost)
      await store.say('a', '排一下', 'start')
      store.takeBack(store.sent[0]!.id)
      vi.mocked(startCommission).mockResolvedValueOnce({ commission_id: 'c1' })
      await store.say('a', '排一下', 'start')
      pushed.item({ session: 'a', entry: brief(30, '排一下') })
      await settle()
      expect(takeBackCommission).not.toHaveBeenCalled()
      expect(store.sent).toEqual([])
    })
    it('and said again in the same words before anything is heard of it: that goes on, and this is stopped as what its own reply says', async () => {
      for (const [made, stopped] of [['c-first', [['c-first', { run: null, ...had }]]], [null, []]] as const) {
        const reply = later<{ commission_id: string }>()
        const [cursor, id] = made ? [30, 'c1'] : [40, 'c2']
        vi.mocked(takeBackCommission).mockClear()
        vi.mocked(startCommission).mockReturnValueOnce(reply.answer).mockResolvedValueOnce({ commission_id: id })
        const saying = store.say('a', '排一下', 'start')
        store.takeBack(store.sent.at(-1)!.id)
        const again = store.say('a', '排一下', 'start')
        await again
        pushed.item({ session: 'a', entry: { ...brief(cursor, '排一下'), commission: id } })
        await settle()
        expect(takeBackCommission).not.toHaveBeenCalled()
        expect(store.sent.map((each) => each.state)).toEqual(['back'])
        if (made) reply.give({ commission_id: made })
        else reply.fail(lost)
        await saying
        // Nothing more is known of it, and what was said since is not it.
        pushed.item({ session: 'a', entry: brief(cursor + 1, '别的') })
        await settle()
        expect(vi.mocked(takeBackCommission).mock.calls).toEqual(stopped)
      }
    })
    it('is still stopped once it turns up where something else was said since', async () => {
      vi.mocked(startCommission).mockRejectedValueOnce(lost)
      await store.say('a', '排一下', 'start')
      store.takeBack(store.sent[0]!.id)
      // It was under way after all: this is not taken.
      vi.mocked(startCommission).mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: 'session_busy' } } } })
      await store.say('a', '先排书房', 'start')
      pushed.sessions({ sessions: [inHand('c1')] })
      pushed.item({ session: 'a', entry: { ...brief(30, '排一下'), request: store.sent.find((each) => each.text === '排一下')!.request } })
      await settle()
      expect(vi.mocked(takeBackCommission).mock.calls).toEqual([['c1', { run: 7, ...had }]])
      expect(store.sent.map((each) => [each.text, each.state])).toEqual([['先排书房', 'failed']])
    })
    describe('from the queue', () => {
      const waits = (cursor: number, text: string, more: Partial<BriefEntry> = {}): BriefEntry => ({ ...brief(cursor, text), id: `c-q:${cursor}`, turn: null, commission: 'c-q', ...more })
      const [given, word] = [waits(30, '再称一遍', { given: true }), waits(32, '先称厨房')]
      const no = (code: string, status = 409) => ({ response: { status, data: { detail: { code } } } })
      const offline = new Error('Network Error')
      /** What the host has on record: how the commission stands (null: it was cleared away), and the rows of what was said to it. */
      function onRecord(status: string | null, rows: number[] = [], session: string | null = null, unheard: number[] = []) {
        const asked = <T>(answer: T) => async () => { if (status === null) throw no('no_commission', 404); return answer as never }
        vi.mocked(getCommissionDetail).mockImplementation(asked({ id: 'c-q', status, session_id: session, unheard }))
        // Something else is on record of it after that.
        vi.mocked(getCommissionEvents).mockImplementation((_id, { after = 0 } = {}) => asked({ items: [...rows, 40].filter((seq) => seq > after).slice(0, 1).map((seq) => ({ seq })) })())
      }
      const unread = () => { for (const ask of [getCommissionDetail, getCommissionEvents]) vi.mocked(ask).mockRejectedValue(offline) }
      /** What the page has come to show by the time the request fails. None of it tells what became of the words. */
      const shows = {
        'it here still': () => {},
        'it nowhere, and its commission with another familiar': () => {
          vi.mocked(getOutline).mockResolvedValue({ turns: [], between: [], cursor: 50 })
          pushed.sessions({ sessions: [row('a', { rev: 41 }), { ...inHand('c-q'), id: 'b', rev: 41 }] })
          pushed.removed({ session: 'a' })
        },
        'it nowhere, and nothing of its commission': () => {
          vi.mocked(getOutline).mockResolvedValue({ turns: [], between: [], cursor: 50 })
          pushed.sessions({ sessions: [], gone: ['a'] })
          pushed.removed({ session: 'a' })
        },
        'another session': () => store.show('b'),
      }
      const taken = (what: BriefEntry, failure: unknown, shown: keyof typeof shows = 'it here still') => {
        vi.mocked(takeBackCommission).mockImplementationOnce(async () => { shows[shown](); await settle(); throw failure })
        return store.takeBackWaiting('a', what).then(() => 'quiet', (told) => { expect(told).toBe(failure); return 'told' }).finally(settle)
      }
      beforeEach(() => {
        pushed.sessions({ sessions: [inHand('c-q')] })
        for (const entry of [given, word]) pushed.item({ session: 'a', entry })
      })
      afterEach(() => {
        for (const ask of [getCommissionDetail, getCommissionEvents]) vi.mocked(ask).mockReset()
        vi.unstubAllGlobals()
      })
      const all = '再称一遍\n先称厨房'
      for (const shown of Object.keys(shows) as (keyof typeof shows)[]) {
        it.each<[string, BriefEntry, unknown, [string | null, number[]?], string | undefined, 'quiet' | 'told']>([
          // The host took it back, and the answer to that was lost.
          ['all of it was stopped', given, lost, ['cancelled'], all, 'quiet'],
          ['a word was taken back, and the rest goes on', word, offline, ['queued', [30]], '先称厨房', 'quiet'],
          ['a word was taken back, and the rest was done since', word, offline, ['done', [30]], '先称厨房', 'quiet'],
          // It was not: the request never came, or the host failed at it.
          ['it waits still', given, offline, ['queued', [30, 32]], undefined, 'told'],
          ['it has begun', given, lost, ['working', [30, 32]], undefined, 'told'],
          ['it is done', given, lost, ['done', [30, 32]], undefined, 'told'],
          ['a word waits still, or was heard', word, offline, ['working', [30, 32]], undefined, 'told'],
          ['a word goes with one that is in no session while the user is asked who is to do it', word, lost, ['waiting_user', [30, 32]], undefined, 'told'],
          ['a word was said to one that was stopped meanwhile', word, lost, ['cancelled', [30, 32]], '先称厨房', 'quiet'],
          ['the host failed at it', word, { response: { status: 500 } }, ['queued', [30, 32]], undefined, 'told'],
          // The host said that there is nothing to take back.
          ['a word was heard', word, no('begun'), ['working', [30, 32]], undefined, 'told'],
          ['a word was taken back before, and nobody could say so then', word, no('begun'), ['queued', [30]], '先称厨房', 'quiet'],
          ['it is at another run of it', given, no('not_taken'), ['working', [30, 32]], undefined, 'told'],
          ['it was cleared away', given, no('no_commission', 404), [null], all, 'quiet'],
          ['a word was cleared away with it', word, no('begun'), [null], '先称厨房', 'quiet'],
        ])(`by what is on record, where the page shows ${shown}: %s`, async (_what, what, failure, record, back, end) => {
          onRecord(...record)
          expect(await taken(what, failure, shown)).toBe(end)
          expect(store.drafts.a).toBe(back)
        })
      }
      /** A while, in which the host is asked again. */
      const wait = async () => { await vi.advanceTimersByTimeAsync(3000); await settle() }
      for (const shown of Object.keys(shows) as (keyof typeof shows)[]) {
        // Nobody could say what became of it. What the host has on record as it can be asked again, and what is in the input then.
        it.each<[string, BriefEntry, unknown, [string | null, number[]?], string | undefined]>([
          ['a word was taken back', word, offline, ['queued', [30]], '先称厨房'],
          ['a word was taken back before, and the host said that there is nothing to take back', word, no('begun'), ['queued', [30]], '先称厨房'],
          ['all of it was stopped', given, offline, ['cancelled'], all],
          ['all of it was cleared away', given, offline, [null], all],
          ['a word was heard', word, offline, ['working', [30, 32]], undefined],
          ['a word was heard, as the host said', word, no('begun'), ['working', [30, 32]], undefined],
          ['it is done', given, offline, ['done', [30, 32]], undefined],
        ])(`where nobody can say, that is told and asked until somebody can, where the page shows ${shown}: %s`, async (_what, what, failure, record, back) => {
          unread()
          expect(await taken(what, failure, shown)).toBe('told')
          for (let times = 0; times < 2; times += 1) {
            await wait()
            expect(store.unsureOf('a')).toBe(failure)
            expect(store.drafts.a).toBeUndefined()
          }
          onRecord(...record)
          await wait()
          expect(store.unsureOf('a')).toBeNull()
          expect(store.drafts.a).toBe(back)
          // That is all there is to it.
          vi.mocked(getCommissionDetail).mockClear()
          pushed.sessions({ sessions: [inHand('c-q')] })
          await wait()
          expect(getCommissionDetail).not.toHaveBeenCalled()
          expect(store.drafts.a).toBe(back)
        })
        // The host was at it still as it was asked: it waited. What comes of that is on record later.
        it.each<[string, BriefEntry, [string | null, number[]?], string | undefined]>([
          ['a word was taken back after all', word, ['queued', [30]], '先称厨房'],
          ['all of it was stopped after all', given, ['cancelled'], all],
          ['it began', word, ['working', [30, 32]], undefined],
        ])(`where it waited still, it is asked again as something happens, where the page shows ${shown}: %s`, async (_what, what, record, back) => {
          onRecord('queued', [30, 32])
          expect(await taken(what, offline, shown)).toBe('told')
          await wait()
          expect(store.unsureOf('a')).toBe(offline)
          // Not for as long as nothing happens.
          vi.mocked(getCommissionDetail).mockClear()
          await wait()
          expect(getCommissionDetail).not.toHaveBeenCalled()
          expect(store.drafts.a).toBeUndefined()
          onRecord(...record)
          pushed.sessions({ sessions: [row('b', { rev: 70 })] })
          await wait()
          expect(store.unsureOf('a')).toBeNull()
          expect(store.drafts.a).toBe(back)
        })
      }
      describe('to one at work, which did not hear it yet', () => {
        const asksAgain = async () => {
          vi.mocked(getCommissionDetail).mockClear()
          pushed.sessions({ sessions: [row('b', { rev: 70 + vi.mocked(getCommissionEvents).mock.calls.length })] })
          await wait()
          return vi.mocked(getCommissionDetail).mock.calls.length > 0
        }
        // The answer is lost: what was asked may be on its way still.
        it.each<[string, number[], number[], string | undefined]>([
          ['it was taken back after all', [30], [], '先称厨房'],
          ['it heard it', [30, 32], [], undefined],
        ])('is asked about until it is settled where the answer is lost: %s', async (_what, rows, unheard, back) => {
          onRecord('working', [30, 32], 'a', [32])
          expect(await taken(word, offline)).toBe('told')
          expect(store.unsureOf('a')).toBe(offline)
          expect(store.drafts.a).toBeUndefined()
          onRecord('working', rows, 'a', unheard)
          expect(await asksAgain()).toBe(true)
          expect(store.unsureOf('a')).toBeNull()
          expect(store.drafts.a).toBe(back)
          expect(await asksAgain()).toBe(false)
        })
        it.each(['begun', 'kept'])('is not to be had back where the host says so (%s), and that is all there is to it', async (code) => {
          onRecord('working', [30, 32], 'a', [32])
          expect(await taken(word, no(code))).toBe('told')
          expect(store.unsureOf('a')).toBeNull()
          expect(store.drafts.a).toBeUndefined()
          expect(await asksAgain()).toBe(false)
        })
        it('but not where the answer to an earlier try was lost: that one may be the one that took it back', async () => {
          onRecord('working', [30, 32], 'a', [32])
          expect(await taken(word, offline)).toBe('told')
          expect(await taken(word, no('kept'))).toBe('told')
          onRecord('working', [30], 'a')
          expect(await asksAgain()).toBe(true)
          expect(store.drafts.a).toBe('先称厨房')
        })
      })
      it('where it is in no session while the user is asked who is to do it, it waits still as well', async () => {
        onRecord('waiting_user', [30, 32])
        expect(await taken(word, offline)).toBe('told')
        onRecord('queued', [30])
        pushed.sessions({ sessions: [row('b', { rev: 70 })] })
        await wait()
        expect(store.drafts.a).toBe('先称厨房')
      })
      it('at work, and asking the user something, it has begun: that is all there is to it, also where it is stopped later', async () => {
        onRecord('waiting_user', [30, 32], 'a')
        expect(await taken(word, no('begun'))).toBe('told')
        expect(store.unsureOf('a')).toBeNull()
        onRecord('cancelled', [30, 32], 'a')
        pushed.sessions({ sessions: [row('b', { rev: 70 })] })
        await wait()
        expect(store.drafts.a).toBeUndefined()
      })
      it('where nobody could say, taken back once more it is back once, whichever of the two did it', async () => {
        for (const [answer, end] of [[no('begun'), 'quiet'], [offline, 'told'], [null, 'quiet']] as const) {
          store.drafts.a = ''
          for (const entry of [given, word]) pushed.item({ session: 'a', entry: { ...entry, rev: store.journal!.last.value + 1 } })
          unread()
          await taken(word, offline)
          if (answer !== offline) onRecord('queued', [30])
          if (answer) expect(await taken(word, answer)).toBe(end)
          else await store.takeBackWaiting('a', word)
          onRecord('queued', [30])
          await wait()
          expect(store.drafts.a).toBe('先称厨房')
        }
      })
      it('where nobody could say, and then all of it is taken back, and was over by then: the word is not lost', async () => {
        unread()
        await taken(word, offline)
        onRecord('done', [30])
        vi.mocked(takeBackCommission).mockResolvedValueOnce({ stopped: false })
        await store.takeBackWaiting('a', given)
        await wait()
        expect(store.drafts.a).toBe('先称厨房')
      })
      it('all of it taken back, what was said to an earlier one stays there: it is not in the input as well', async () => {
        pushed.item({ session: 'a', entry: { ...word, earlier: true, rev: store.journal!.last.value + 1 } })
        vi.mocked(takeBackCommission).mockReset().mockResolvedValueOnce({ stopped: true })
        await store.takeBackWaiting('a', given)
        await wait()
        expect(store.drafts.a).toBe(given.text)
      })
      it('where nobody could say, that is not said any more once the user goes on with something else; it is looked up all the same', async () => {
        unread()
        await taken(word, offline)
        store.hush('b')
        expect(store.unsureOf('a')).toBe(offline)
        store.hush('a')
        await wait()
        expect(store.unsureOf('a')).toBeNull()
        onRecord('queued', [30])
        await wait()
        expect(store.drafts.a).toBe('先称厨房')
      })
      it('where nobody could say before the page was loaded anew, it is asked then: also of what was on its way', async () => {
        for (const answer of [offline, null]) {
          sessionStorage.clear()
          unread()
          vi.mocked(getSessions).mockResolvedValue(list(inHand('c-q'), row('b')))
          if (answer) await taken(word, answer)
          else {
            vi.mocked(takeBackCommission).mockReturnValueOnce(new Promise(() => {}))
            void store.takeBackWaiting('a', word)
            await settle()
          }
          store.stop()
          onRecord('queued', [30])
          setActivePinia(createPinia())
          store = useAgencyStore()
          store.show('a')
          await store.start()
          await settle()
          expect(store.drafts.a).toBe('先称厨房')
          // And not once more with the next one.
          store.stop()
          setActivePinia(createPinia())
          store = useAgencyStore()
          store.show('a')
          await store.start()
          await settle()
          expect(store.drafts.a).toBe('先称厨房')
          for (const entry of [given, word]) pushed.item({ session: 'a', entry })
          store.drafts.a = ''
        }
      })
      it('where nobody can say after the page was loaded anew either, that is told; not where the host says that it waits, nor once the user went on', async () => {
        const anew = async () => {
          store.stop()
          setActivePinia(createPinia())
          store = useAgencyStore()
          store.show('a')
          await store.start()
          await settle()
        }
        unread()
        await taken(word, offline)
        await anew()
        expect(store.unsureOf('a')).toBe(offline)
        store.hush('a')
        await wait()
        expect(store.unsureOf('a')).toBeNull()
        onRecord('queued', [30, 32])
        await anew()
        unread()
        pushed.sessions({ sessions: [row('b', { rev: 70 })] })
        await wait()
        expect(store.unsureOf('a')).toBeNull()
      })
      it('back in the input, it cannot be taken back again before what is shown is of after that, also where that cannot be read at first', async () => {
        onRecord('queued', [30])
        vi.mocked(getOutline).mockRejectedValueOnce(offline)
        await store.takeBackWaiting('a', word)
        await settle()
        expect(store.journal!.said().map((each) => each.id)).toContain(word.id)
        await store.takeBackWaiting('a', word)
        expect(store.taking.has('a')).toBe(true)
        vi.mocked(getOutline).mockResolvedValue({ turns: [], between: [given], cursor: 50 })
        await wait()
        expect(store.taking.has('a')).toBe(false)
        expect(store.journal!.said().map((each) => each.id)).not.toContain(word.id)
        expect(takeBackCommission).toHaveBeenCalledTimes(1)
        expect(store.drafts.a).toBe('先称厨房')
      })
      it('once at a time, also where the page was left and come back to meanwhile: it is back once', async () => {
        onRecord('queued', [30])
        const reply = later<never>()
        vi.mocked(takeBackCommission).mockReturnValueOnce(reply.answer)
        const first = store.takeBackWaiting('a', word)
        store.show('b')
        store.show('a')
        expect(store.taking.has('a')).toBe(true)
        await store.takeBackWaiting('a', word)
        reply.fail(offline)
        await first
        expect(takeBackCommission).toHaveBeenCalledTimes(1)
        expect(store.drafts.a).toBe('先称厨房')
      })
      it('not once more before it is gone from what is shown: it is back once', async () => {
        onRecord('queued', [30])
        const read = later<Awaited<ReturnType<typeof getOutline>>>()
        vi.mocked(getOutline).mockReturnValueOnce(read.answer)
        await store.takeBackWaiting('a', word)
        // Nothing was pushed of that yet, and it stands there still.
        expect(store.journal!.said().map((each) => each.id)).toContain(word.id)
        vi.mocked(takeBackCommission).mockRejectedValueOnce(no('begun'))
        await store.takeBackWaiting('a', word)
        expect(store.taking.has('a')).toBe(true)
        read.give({ turns: [], between: [given], cursor: 50 })
        await settle()
        expect(store.taking.has('a')).toBe(false)
        expect(store.journal!.said().map((each) => each.id)).not.toContain(word.id)
        expect(takeBackCommission).toHaveBeenCalledTimes(1)
        expect(store.drafts.a).toBe('先称厨房')
        vi.mocked(takeBackCommission).mockReset().mockResolvedValue({})
      })
      it('nor where the page was left while that was read, and come back to', async () => {
        onRecord('queued', [30])
        const [read, anew] = [later<Awaited<ReturnType<typeof getOutline>>>(), later<Awaited<ReturnType<typeof getOutline>>>()]
        vi.mocked(getOutline).mockReturnValueOnce(read.answer)
        await store.takeBackWaiting('a', word)
        store.show('b')
        read.give({ turns: [], between: [given], cursor: 50 })
        await settle()
        vi.mocked(getOutline).mockReturnValueOnce(anew.answer)
        store.show('a')
        expect(store.taking.has('a')).toBe(true)
        anew.give({ turns: [], between: [given], cursor: 50 })
        await settle()
        expect(store.taking.has('a')).toBe(false)
      })
      it('back in the input, it is there after the page was loaded anew also where there is room to keep it only once', async () => {
        const long = { ...word, text: '称'.repeat(400) }
        pushed.item({ session: 'a', entry: { ...long, rev: 60 } })
        // As much as one of them, and a little.
        const kept = new Map<string, string>()
        vi.stubGlobal('sessionStorage', {
          getItem: (key: string) => kept.get(key) ?? null,
          setItem: (key: string, what: string) => {
            if ([...kept].reduce((sum, [each, had]) => sum + (each === key ? 0 : had.length), what.length) > 700) throw new Error('QuotaExceededError')
            kept.set(key, what)
          },
        })
        unread()
        await taken(long, offline)
        onRecord('queued', [30])
        await wait()
        store.stop()
        setActivePinia(createPinia())
        store = useAgencyStore()
        expect(store.drafts.a).toBe(long.text)
      })
      it('where the host says how it stands, that is not looked up', async () => {
        vi.mocked(takeBackCommission).mockResolvedValueOnce({ stopped: false })
        await store.takeBackWaiting('a', given)
        await settle()
        expect(store.drafts.a).toBeUndefined()
        // Not stopped, and not even down as that: it goes on. Down as stopped, and not all of it closed: nobody goes on with it.
        for (const [status, back] of [['queued', undefined], ['cancelled', all]] as const) {
          expect(await taken(given, { response: { status: 500, data: { detail: { code: 'stop_unclosed', status } } } })).toBe('told')
          expect(store.drafts.a).toBe(back)
        }
        expect(getCommissionDetail).not.toHaveBeenCalled()
      })
    })
    it('from the queue: a word of it alone, or with what it was given all that was said to it; and stays where it is refused', async () => {
      const waits = (cursor: number, text: string, more: Partial<BriefEntry> = {}): BriefEntry => ({ ...brief(cursor, text), id: `c-q:${cursor}`, turn: null, commission: 'c-q', ...more })
      const [given, first, second] = [waits(30, '再称一遍', { given: true }), waits(32, '先称厨房'), waits(33, '再称书房')]
      pushed.sessions({ sessions: [inHand('c-q')] })
      for (const entry of [given, first, second, waits(34, '她说的', { from: 'character' })]) pushed.item({ session: 'a', entry })
      vi.mocked(takeBackCommission).mockRejectedValueOnce(new Error('begun'))
      await expect(store.takeBackWaiting('a', first)).rejects.toThrow('begun')
      await settle()
      expect(store.drafts.a).toBeUndefined()
      await store.takeBackWaiting('a', first)
      await settle()
      expect(vi.mocked(takeBackCommission).mock.lastCall).toEqual(['c-q', { entry: 'c-q:32' }])
      expect(store.drafts.a).toBe('先称厨房')
      store.drafts.a = ''
      await store.takeBackWaiting('a', given)
      expect(vi.mocked(takeBackCommission).mock.lastCall).toEqual(['c-q', { run: 7 }])
      expect(store.drafts.a).toBe('再称一遍\n先称厨房\n再称书房')
    })
    it('and not stopped, that is told; not where it was over by then', async () => {
      pushed.sessions({ sessions: [inHand('c-new')] })
      for (const [code, told] of [['not_taken', false], ['stop_unclosed', true]] as const) {
        const failure = { response: { status: 409, data: { detail: { code } } } }
        vi.mocked(takeBackCommission).mockRejectedValueOnce(failure)
        await store.say('a', '排一下', 'start')
        store.takeBack(store.sent.at(-1)!.id)
        await settle()
        expect(store.unstopped).toEqual(told ? { commission: 'c-new', run: 7, failure } : null)
      }
    })
  })
  it('said again in the same words where it could not be sent, that takes the place of the other: put back as well, it would be said twice', async () => {
    pushed.open()
    vi.mocked(startCommission).mockRejectedValueOnce({ response: { status: 503 } }).mockResolvedValueOnce({ commission_id: 'c1' })
    await store.say('a', '排一下', 'start')
    await store.say('a', '排一下', 'start')
    pushed.item({ session: 'a', entry: brief(30, '排一下') })
    await settle()
    expect(store.sent.map((each) => [each.id, each.state])).toEqual([])
  })
  it('goes by what became of it where that is known, not by its words', async () => {
    pushed.open()
    vi.mocked(startCommission).mockResolvedValueOnce({ commission_id: 'c-mine' })
    await store.say('a', '排一下', 'start')
    // Said in another window, in the same words.
    pushed.item({ session: 'a', entry: brief(30, '排一下') })
    expect(store.sent).toHaveLength(1)
    pushed.item({ session: 'a', entry: { ...brief(31, '排一下'), commission: 'c-mine' } })
    expect(store.sent).toEqual([])
  })
  it('is there once where the reply was lost and it turns up after all', async () => {
    pushed.open()
    vi.mocked(startCommission).mockRejectedValueOnce(new Error('Network Error'))
    await store.say('a', '排一下', 'start')
    expect(store.sent.map((each) => each.state)).toEqual(['failed'])
    // (Said the same elsewhere, it is not that: this may have gone nowhere.)
    pushed.item({ session: 'a', entry: brief(30, '排一下') })
    expect(store.sent.map((each) => each.state)).toEqual(['failed'])
    pushed.item({ session: 'a', entry: { ...brief(31, '排一下'), request: store.sent[0]!.request } })
    expect(store.sent).toEqual([])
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
  it('asked beside the work, no answer is not shown as an empty one', async () => {
    const late = { success: true, ask_id: 'x', answer: '', text: '', cancelled: true, error: 'ephemeral side-question timed out' }
    for (const answer of [late, { success: true, answer: '  ' }, { success: true, answer: '写了一半', error: 'gone' }, { success: false, answer: '不行' }]) {
      vi.mocked(askEphemeralCommission).mockResolvedValueOnce(answer as never)
      await store.say('a', '还剩几箱', 'aside')
      expect(store.aside).toMatchObject({ state: 'failed' })
    }
    vi.mocked(askEphemeralCommission).mockResolvedValueOnce({ success: true, text: ' 还剩 12 箱\n', error: null } as never)
    await store.say('a', '还剩几箱', 'aside')
    expect(store.aside).toMatchObject({ state: 'answered', answer: '还剩 12 箱' })
  })
  it('is said not to have arrived where the host wrote it down and could not pass it on', async () => {
    pushed.open()
    for (const [cursor, text, failure, states] of [
      [20, '再称一下', { response: { status: 409, data: { detail: { code: 'not_taken' } } } }, ['failed']],
      // Of a reply that got lost nothing is known, and there it is, by its number.
      [30, '再排一下', new Error('Network Error'), []],
    ] as const) {
      const reply = later<never>()
      vi.mocked(tellCommission).mockReturnValueOnce(reply.answer)
      const saying = store.say('a', text, 'tell')
      // No question was on the screen: what waits for one is not answered by it.
      expect(tellCommission).toHaveBeenLastCalledWith(expect.any(String), text, { question_id: null, request: expect.any(String) })
      pushed.item({ session: 'a', entry: { ...brief(cursor, text), request: vi.mocked(tellCommission).mock.lastCall![2]!.request } })
      await settle()
      expect(shown()).toEqual([])
      reply.fail(failure)
      await saying
      expect(store.sent.map((each) => each.state)).toEqual(states)
      for (const each of store.sent) store.takeBack(each.id)
    }
    expect(store.drafts.a).toBe('再称一下')
  })
  describe('and no reply came', () => {
    const offline = new Error('Network Error')
    const request = () => vi.mocked(tellCommission).mock.lastCall![2]!.request!
    beforeEach(async () => {
      vi.mocked(getSessions).mockResolvedValue(list(row('a', { commission: { id: 'c1', status: 'working' } as SessionRow['commission'] })))
      await store.loadSessions()
      vi.mocked(tellCommission).mockRejectedValueOnce(offline)
    })
    it('the host is asked by its number until it says so, and shows it once', async () => {
      vi.mocked(settleRequest).mockRejectedValueOnce(offline).mockResolvedValueOnce({ state: 'going' }).mockResolvedValueOnce({ state: 'taken' })
      await store.say('a', '再称一下', 'tell')
      await settle()
      expect(settleRequest).toHaveBeenCalledWith(request(), 'c1')
      expect(store.sent.map((each) => each.state)).toEqual(['failed'])
      for (let tries = 0; tries < 2; tries += 1) { await vi.advanceTimersByTimeAsync(3000); await settle() }
      expect(store.sent.map((each) => each.state)).toEqual(['there'])
      pushed.item({ session: 'a', entry: { ...brief(30, '再称一下'), request: request() } })
      await settle()
      expect(store.sent).toEqual([])
      expect(tellCommission).toHaveBeenCalledTimes(1)
    })
    it('it is not said to have arrived for words that are the same: those have another number', async () => {
      await store.say('a', '再称一下', 'tell')
      pushed.item({ session: 'a', entry: { ...brief(30, '再称一下'), request: 'of another window' } })
      await settle()
      expect(store.sent.map((each) => each.state)).toEqual(['failed'])
      pushed.item({ session: 'a', entry: { ...brief(31, '再称一下'), request: request() } })
      await settle()
      expect(store.sent).toEqual([])
    })
    it('what the host does not have is said again as something new', async () => {
      vi.mocked(settleRequest).mockResolvedValueOnce({ state: 'not_taken' })
      await store.say('a', '再称一下', 'tell')
      await settle()
      const first = request()
      store.takeBack(store.sent[0]!.id)
      expect([store.sent, store.drafts.a]).toEqual([[], '再称一下'])
      await store.say('a', '再称一下', 'tell')
      expect(request()).not.toBe(first)
      expect(tellCommission).toHaveBeenCalledTimes(2)
      expect(settleRequest).toHaveBeenCalledTimes(1)
    })
    it('wanted back and said again in the same words, it is heard once where the host has it', async () => {
      vi.mocked(settleRequest).mockRejectedValueOnce(offline).mockResolvedValueOnce({ state: 'taken' })
      await store.say('a', '再称一下', 'tell')
      await settle()
      store.takeBack(store.sent[0]!.id)
      await store.say('a', '再称一下', 'tell')
      expect(tellCommission).toHaveBeenCalledTimes(1)
      expect(store.sent.map((each) => [each.text, each.state])).toEqual([['再称一下', 'there']])
    })
    it('and it turns up while the host is asked, it is not sent again either', async () => {
      const asked = later<never>()
      vi.mocked(settleRequest).mockRejectedValueOnce(offline).mockReturnValueOnce(asked.answer)
      await store.say('a', '再称一下', 'tell')
      await settle()
      const first = request()
      store.takeBack(store.sent[0]!.id)
      const again = store.say('a', '再称一下', 'tell')
      pushed.item({ session: 'a', entry: { ...brief(30, '再称一下'), request: first } })
      await settle()
      asked.give({ state: 'taken' } as never)
      await again
      expect(tellCommission).toHaveBeenCalledTimes(1)
      expect(store.sent).toEqual([])
    })
    it('wanted back and said again while nobody can say, it waits for that, and is not sent beside it', async () => {
      vi.mocked(settleRequest).mockRejectedValueOnce(offline).mockResolvedValueOnce({ state: 'going' }).mockResolvedValueOnce({ state: 'not_taken' })
      await store.say('a', '再称一下', 'tell')
      await settle()
      store.takeBack(store.sent[0]!.id)
      store.drafts.a = ''
      await store.say('a', '再称一下', 'tell')
      expect(tellCommission).toHaveBeenCalledTimes(1)
      // It is where it can be sent from, and why it was not is said.
      expect([store.drafts.a, store.unsureOf('a')]).toEqual(['再称一下', offline])
      store.hush('a')
      expect(store.unsureOf('a')).toBeNull()
      await vi.advanceTimersByTimeAsync(3000)
      await settle()
      // It never came: now it goes.
      expect([store.sent, store.drafts.a]).toEqual([[], '再称一下'])
      store.drafts.a = ''
      await store.say('a', '再称一下', 'tell')
      expect(tellCommission).toHaveBeenCalledTimes(2)
    })
    it.each(['taken', 'not_taken', 'offline'])('to leave off what is being done for it is more than was said, in the same words as well: %s', async (state) => {
      if (state === 'offline') vi.mocked(settleRequest).mockRejectedValue(offline)
      else vi.mocked(settleRequest).mockResolvedValue({ state } as never)
      await store.say('a', '再称一下', 'tell')
      store.takeBack(store.sent[0]!.id)
      store.drafts.a = ''
      await store.say('a', '再称一下', 'redirect')
      expect(redirectCommission).toHaveBeenCalledTimes(1)
      await settle()
      expect(store.sent.filter((each) => each.state !== 'back').map((each) => [each.how, each.state])).toEqual([['redirect', 'there']])
      // The other way round it was said, and more.
      vi.mocked(redirectCommission).mockClear().mockRejectedValueOnce(offline)
      vi.mocked(settleRequest).mockReset().mockResolvedValueOnce({ state: 'going' }).mockResolvedValue({ state: 'taken' })
      vi.mocked(tellCommission).mockClear()
      await store.say('a', '换一箱', 'redirect')
      await store.say('a', '换一箱', 'tell')
      expect(tellCommission).not.toHaveBeenCalled()
    })
    it.each([['taken', []], ['not_taken', ['c2']]])('whatever is in hand by then, it is the same familiar that heard it: %s', async (state, told) => {
      vi.mocked(settleRequest).mockReset().mockRejectedValueOnce(offline).mockResolvedValue({ state } as never)
      await store.say('a', '再称一下', 'tell')
      await settle()
      vi.mocked(tellCommission).mockClear()
      vi.mocked(getSessions).mockResolvedValue(list(row('a', { commission: { id: 'c2', status: 'working' } as SessionRow['commission'] })))
      await store.loadSessions()
      await store.say('a', '再称一下', 'tell')
      expect(settleRequest).toHaveBeenLastCalledWith(expect.any(String), 'c1')
      expect(vi.mocked(tellCommission).mock.calls.map((call) => call[0])).toEqual(told)
    })
    it('nor is it sent beside it where it was written anew, and not put back', async () => {
      vi.mocked(settleRequest).mockRejectedValue(offline)
      await store.say('a', '再称一下', 'tell')
      await settle()
      for (let time = 0; time < 2; time += 1) {
        store.drafts.a = ''
        await store.say('a', '再称一下', 'tell')
        expect([store.drafts.a, store.unsureOf('a'), store.sent.map((each) => each.state)]).toEqual(['再称一下', offline, ['back']])
      }
      expect(tellCommission).toHaveBeenCalledTimes(1)
      // It never came: what is said now takes its place.
      vi.mocked(settleRequest).mockReset().mockResolvedValue({ state: 'not_taken' })
      store.drafts.a = ''
      await store.say('a', '再称一下', 'tell')
      expect(tellCommission).toHaveBeenCalledTimes(2)
      expect(store.sent.map((each) => [each.text, each.state])).toEqual([['再称一下', 'there']])
    })
    it('is asked about where whoever stands before the host says why there is no reply, and not where that passes nothing on', async () => {
      const says = (status: number, code: string) => ({ response: { status, data: { detail: { code } } } })
      vi.mocked(settleRequest).mockReset().mockResolvedValue({ state: 'going' })
      vi.mocked(tellCommission).mockReset().mockRejectedValueOnce(says(502, 'agent_unreachable')).mockRejectedValueOnce(says(501, 'remote_backend'))
      await store.say('a', '甲', 'tell')
      await settle()
      expect(settleRequest).toHaveBeenCalledTimes(1)
      vi.mocked(settleRequest).mockReset().mockResolvedValue({ state: 'taken' })
      await vi.advanceTimersByTimeAsync(3000)
      await store.say('a', '乙', 'tell')
      await settle()
      expect(settleRequest).toHaveBeenCalledTimes(1)
      expect(store.sent.map((each) => [each.text, each.state])).toEqual([['甲', 'there'], ['乙', 'failed']])
    })
    describe('whatever comes meanwhile', () => {
      const idle = () => vi.mocked(getSessions).mockResolvedValue(list(row('a', { commission: null })))
      const working = (id: string, run = 1) => vi.mocked(getSessions).mockResolvedValue(list(row('a', { commission: { id, status: 'working', run } as SessionRow['commission'] })))
      const begun = () => vi.mocked(startCommission).mock.lastCall![2]!
      beforeEach(async () => {
        idle()
        await store.loadSessions()
        vi.mocked(takeBackCommission).mockClear()
        vi.mocked(settleRequest).mockReset().mockRejectedValue(offline)
        vi.mocked(tellCommission).mockReset().mockResolvedValue({ success: true })
        vi.mocked(startCommission).mockReset().mockRejectedValueOnce(offline).mockResolvedValue({ commission_id: 'c10', run: 2 })
      })
      it('not taken, and gone on with since: it is in the journal, and no more said to have gone nowhere', async () => {
        vi.mocked(settleRequest).mockResolvedValue({ state: 'not_taken' })
        await store.say('a', '甲', 'start')
        await settle()
        expect(store.sent.map((each) => [each.state, each.known])).toEqual([['failed', 'not']])
        pushed.item({ session: 'a', entry: { ...brief(30, '甲'), request: 'another' } })
        await settle()
        expect(store.sent).toHaveLength(1)
        pushed.item({ session: 'a', entry: { ...brief(31, '甲'), request: begun() } })
        await settle()
        expect(store.sent).toEqual([])
      })
      it('taken back before there was a reply, and said again: the host is asked, and it goes on where it has it', async () => {
        const reply = later<never>()
        vi.mocked(startCommission).mockReset().mockReturnValueOnce(reply.answer)
        const first = store.say('a', '甲', 'start')
        store.takeBack(store.sent[0]!.id)
        store.drafts.a = ''
        // Nobody can say: it is in the input again, and why is said, though no try has failed.
        await store.say('a', '甲', 'start')
        expect([store.drafts.a, store.unsureOf('a')]).toEqual(['甲', expect.any(Error)])
        store.drafts.a = ''
        vi.mocked(settleRequest).mockResolvedValue({ state: 'taken', commission_id: 'c9', run: 1 })
        await store.say('a', '甲', 'start')
        reply.give({ commission_id: 'c9', run: 1 } as never)
        await first
        await settle()
        expect(startCommission).toHaveBeenCalledTimes(1)
        expect(takeBackCommission).not.toHaveBeenCalled()
        expect([store.drafts.a, store.sent.map((each) => each.state)]).toEqual(['', ['there']])
      })
      it.each([[true, []], [false, [['c9', { run: 1, ...had }]]]])('taken back, what it began is stopped, and not where the user told that more since: %s', async (more, stopped) => {
        await store.say('a', '甲', 'start')
        await settle()
        store.takeBack(store.sent[0]!.id)
        working('c9')
        await store.loadSessions()
        store.drafts.a = ''
        if (more) await store.say('a', '甲改过', 'tell')
        vi.mocked(settleRequest).mockResolvedValue({ state: 'taken', commission_id: 'c9', run: 1 })
        await vi.advanceTimersByTimeAsync(3000)
        await settle()
        expect(vi.mocked(takeBackCommission).mock.calls).toEqual(stopped)
      })
      it.each([[true, [['c9', { run: 1, ...had }]]], [false, []]])('taken back as it began, it is stopped where all that is new is what was carried along from an earlier one: %s', async (earlier, stopped) => {
        await store.say('a', '甲', 'start')
        await settle()
        store.takeBack(store.sent[0]!.id)
        working('c9')
        await store.loadSessions()
        const told = brief(store.journal!.last.value + 5, '早先说的')
        pushed.item({ session: 'a', entry: { ...told, turn: null, commission: 'c9', ...(earlier && { earlier }) } })
        vi.mocked(settleRequest).mockResolvedValue({ state: 'taken', commission_id: 'c9', run: 1 })
        await vi.advanceTimersByTimeAsync(3000)
        await settle()
        expect(vi.mocked(takeBackCommission).mock.calls).toEqual(stopped)
      })
      it.each([
        ['from elsewhere, and this never arrived', false, 'not_taken', [['failed', 'not']]], ['from elsewhere, and this did as well', false, 'taken', []],
        ['by its number', true, 'going', []],
      ] as const)('in the journal before there was a reply, which never came: %s', async (_what, numbered, state, left) => {
        working('c9')
        await store.loadSessions()
        const reply = later<never>()
        vi.mocked(tellCommission).mockReset().mockReturnValueOnce(reply.answer)
        vi.mocked(settleRequest).mockReset().mockResolvedValue({ state } as never)
        const saying = store.say('a', '甲', 'tell')
        const request = vi.mocked(tellCommission).mock.lastCall![2]!.request!
        pushed.item({ session: 'a', entry: { ...brief(30, '甲'), commission: 'c9', ...(numbered && { request }) } })
        await settle()
        expect(store.sent).toEqual([])
        reply.fail(offline)
        await saying
        await settle()
        expect(store.sent.map((each) => [each.state, each.known])).toEqual(left)
        expect(vi.mocked(settleRequest).mock.calls).toEqual(numbered ? [] : [[request, 'c9']])
      })
      it('put back as nobody could say, and changed there by the user: the same begun from elsewhere since is not stopped for it', async () => {
        await store.say('a', '甲', 'start')
        await settle()
        // (They only said it again: they did not want it back.)
        await store.say('a', '甲', 'start')
        expect([store.drafts.a, store.sent.map((each) => [each.state, each.bounced])]).toEqual(['甲', [['back', true]]])
        store.drafts.a = '甲改过'
        working('c-theirs')
        await store.loadSessions()
        pushed.item({ session: 'a', entry: { ...brief(30, '甲'), commission: 'c-theirs', given: true } as BriefEntry })
        await settle()
        expect([vi.mocked(takeBackCommission).mock.calls, store.drafts.a]).toEqual([[], '甲改过'])
        // What the host says of it is what counts.
        vi.mocked(settleRequest).mockResolvedValue({ state: 'not_taken' })
        await vi.advanceTimersByTimeAsync(3000)
        await settle()
        expect([vi.mocked(takeBackCommission).mock.calls, store.drafts.a, store.sent]).toEqual([[], '甲改过', []])
      })
      it('handed over, and over before it began: that the journal has it is not that it was heard, also where it is said once more', async () => {
        for (const again of [false, true]) {
          idle()
          await store.loadSessions()
          vi.mocked(startCommission).mockReset().mockRejectedValueOnce(offline).mockResolvedValue({ commission_id: 'c10', run: 2 })
          const asked = later<never>()
          vi.mocked(settleRequest).mockReset().mockRejectedValueOnce(offline).mockReturnValueOnce(asked.answer).mockResolvedValue({ state: 'not_taken' })
          await store.say('a', '甲', 'start')
          await settle()
          const number = begun()
          store.takeBack(store.sent.at(-1)!.id)
          const said = again ? (store.drafts.a = '', store.say('a', '甲', 'start')) : null
          pushed.sessions({ sessions: [row('a', { rev: again ? 60 : 50, commission: { id: 'c9', status: 'failed' } as SessionRow['commission'] })] })
          pushed.item({ session: 'a', entry: { ...brief(again ? 31 : 30, '甲'), commission: 'c9', run: 1, given: true, request: number } })
          await settle()
          asked.give({ state: 'not_taken' } as never)
          await said
          await vi.advanceTimersByTimeAsync(3000)
          await settle()
          expect(takeBackCommission).not.toHaveBeenCalled()
          expect(store.drafts.a).toBe(again ? '' : '甲')
          expect(startCommission).toHaveBeenCalledTimes(again ? 2 : 1)
          store.drafts.a = ''
        }
      })
      it.each([[true, []], [false, [['c9', { run: 1, ...had }]]]])('its own reply comes before it is known whether what was said since arrived: %s, and that decides still', async (arrived, stopped) => {
        const [first, second] = [later<never>(), later<never>()]
        vi.mocked(startCommission).mockReset().mockReturnValueOnce(first.answer)
        vi.mocked(tellCommission).mockReset().mockReturnValueOnce(second.answer)
        const saying = store.say('a', '甲', 'start')
        store.takeBack(store.sent[0]!.id)
        store.drafts.a = ''
        working('c9')
        await store.loadSessions()
        const told = store.say('a', '甲改过', 'tell')
        first.give({ commission_id: 'c9', run: 1 } as never)
        await saying
        expect(takeBackCommission).not.toHaveBeenCalled()
        vi.mocked(settleRequest).mockResolvedValue({ state: 'taken', commission_id: 'c9', run: 1 })
        if (arrived) second.give({ success: true } as never)
        else second.fail({ response: { status: 409, data: { detail: { code: 'not_taken' } } } })
        await told
        await vi.advanceTimersByTimeAsync(3000)
        await settle()
        expect(vi.mocked(takeBackCommission).mock.calls).toEqual(stopped)
      })
      it('told the same words since, as something to leave off for: that goes on, and what was seen as it was taken back stays what it was', async () => {
        await store.say('a', '甲', 'start')
        await settle()
        const [mine] = store.sent
        store.takeBack(mine!.id)
        const had = { ...mine!.had }
        working('c9')
        await store.loadSessions()
        store.drafts.a = ''
        vi.mocked(redirectCommission).mockResolvedValueOnce({} as never)
        await store.say('a', '甲', 'redirect')
        pushed.item({ session: 'a', entry: { ...brief(30, '甲'), commission: 'c9', request: vi.mocked(redirectCommission).mock.lastCall![3]! } })
        await settle()
        expect(mine!.had).toEqual(had)
        vi.mocked(settleRequest).mockResolvedValue({ state: 'taken', commission_id: 'c9', run: 1 })
        await vi.advanceTimersByTimeAsync(3000)
        await settle()
        expect(takeBackCommission).not.toHaveBeenCalled()
      })
      it('what the host refused is not among what had been said by then', async () => {
        working('c9')
        await store.loadSessions()
        vi.mocked(tellCommission).mockReset().mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: 'not_taken' } } } }).mockRejectedValueOnce(offline)
        await store.say('a', '乙', 'tell')
        await store.say('a', '丙', 'tell')
        const unknown = vi.mocked(tellCommission).mock.lastCall![2]!.request!
        await store.say('a', '甲', 'start')
        await settle()
        const mine = store.sent.find((each) => each.text === '甲')!
        store.takeBack(mine.id)
        expect(mine.had!.own).toEqual([unknown])
      })
      it('told more from another window since, of which nothing is known here: it goes on, and has what is in the input', async () => {
        await store.say('a', '甲', 'start')
        await settle()
        store.takeBack(store.sent[0]!.id)
        working('c9')
        await store.loadSessions()
        store.drafts.a += '\n还没说的'
        vi.mocked(takeBackCommission).mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: 'told_since' } } } })
        vi.mocked(settleRequest).mockResolvedValue({ state: 'taken', commission_id: 'c9', run: 1 })
        await vi.advanceTimersByTimeAsync(3000)
        await settle()
        expect(vi.mocked(takeBackCommission).mock.calls).toEqual([['c9', { run: 1, seen: 5, own: [] }]])
        expect([store.drafts.a, store.unstopped]).toEqual(['还没说的', null])
      })
      it.each([
        ['arrived', {}, []], ['refused', { response: { status: 409, data: { detail: { code: 'not_taken' } } } }, [['c9', { run: 1, ...had }]]],
      ] as const)('nobody can say yet whether what the user told it since arrived: that it %s decides', async (what, failure, stopped) => {
        await store.say('a', '甲', 'start')
        await settle()
        store.takeBack(store.sent[0]!.id)
        working('c9')
        await store.loadSessions()
        store.drafts.a = ''
        const reply = later<never>()
        vi.mocked(tellCommission).mockReset().mockReturnValue(reply.answer)
        const told = store.say('a', '甲改过', 'tell')
        vi.mocked(settleRequest).mockResolvedValue({ state: 'taken', commission_id: 'c9', run: 1 })
        // The journal has it as well by then: nor does that settle it.
        pushed.item({ session: 'a', entry: { ...brief(30, '甲'), commission: 'c9', run: 1, request: begun() } })
        await vi.advanceTimersByTimeAsync(3000)
        await settle()
        expect(takeBackCommission).not.toHaveBeenCalled()
        // Every few seconds, and not all the time.
        const asked = vi.mocked(settleRequest).mock.calls.length
        await vi.advanceTimersByTimeAsync(9000)
        expect(vi.mocked(settleRequest).mock.calls.length - asked).toBeLessThan(8)
        if (what === 'arrived') reply.give({ success: true } as never)
        else reply.fail(failure)
        await told
        await vi.advanceTimersByTimeAsync(3000)
        await settle()
        expect(vi.mocked(takeBackCommission).mock.calls).toEqual(stopped)
        expect(store.sent.filter((each) => each.state === 'back')).toEqual([])
      })
      it.each([
        ['改过的\n甲\n乙', '改过的\n乙'], ['甲\n乙', '乙'], ['改过的\n甲改过', '改过的\n甲改过'],
        // Which of them it is nobody can say.
        ['改过的\n甲\n甲', '改过的\n甲\n甲'],
      ])('what stands over it in the input was changed: it is found by its own line, in 「%s」', async (written, left) => {
        store.drafts.a = '先前写的'
        working('c1')
        await store.loadSessions()
        vi.mocked(tellCommission).mockReset().mockRejectedValueOnce(offline)
        await store.say('a', '甲', 'tell')
        await settle()
        store.takeBack(store.sent.at(-1)!.id)
        store.drafts.a = written
        vi.mocked(settleRequest).mockResolvedValue({ state: 'taken' })
        await vi.advanceTimersByTimeAsync(3000)
        await settle()
        expect(store.drafts.a).toBe(left)
      })
    })
    describe('several of them put back, and sent as they stand', () => {
      const answers = (first: string, second: string) => vi.mocked(settleRequest).mockReset().mockImplementation(async (request) => {
        const state = request === firstOf ? first : second
        if (state === 'offline') throw offline
        return { state } as never
      })
      let firstOf = ''
      beforeEach(async () => {
        vi.mocked(settleRequest).mockReset().mockRejectedValue(offline)
        vi.mocked(tellCommission).mockReset().mockRejectedValueOnce(offline).mockRejectedValueOnce(offline).mockResolvedValue({ success: true })
        await store.say('a', '甲', 'tell')
        firstOf = request()
        await store.say('a', '乙', 'tell')
        await settle()
        for (const each of [...store.sent]) store.takeBack(each.id)
        vi.mocked(tellCommission).mockClear()
        store.drafts.a = ''
      })
      it.each([
        ['taken', 'taken', '甲\n乙', []], ['taken', 'not_taken', '甲\n乙', ['乙']], ['not_taken', 'taken', '甲\n乙', ['甲']], ['not_taken', 'not_taken', '甲\n乙', ['甲\n乙']],
        ['taken', 'taken', '甲\n乙\n丙', ['丙']], ['taken', 'not_taken', '甲\n乙改过', ['乙改过']], ['taken', 'taken', '乙', []],
      ])('%s, %s: of 「%s」 what the host has is not sent again', async (first, second, words, sent) => {
        answers(first, second)
        await store.say('a', words, 'tell')
        await settle()
        expect(vi.mocked(tellCommission).mock.calls.map((call) => call[1])).toEqual(sent)
        expect(store.drafts.a).toBe('')
      })
      it('none of it goes while nobody can say of one of them; and it leaves the input as that is known', async () => {
        answers('taken', 'offline')
        store.drafts.a = '还在写的'
        await store.say('a', '甲\n乙\n丙', 'tell')
        expect(tellCommission).not.toHaveBeenCalled()
        expect([store.drafts.a, store.unsureOf('a')]).toEqual(['还在写的\n乙\n丙', offline])
        answers('taken', 'taken')
        await vi.advanceTimersByTimeAsync(3000)
        await settle()
        expect(store.drafts.a).toBe('还在写的\n丙')
      })
    })
    it('what is said is on the screen at once, and other words do not wait for it at all', async () => {
      const asked = later<never>()
      vi.mocked(settleRequest).mockReset().mockReturnValue(asked.answer)
      await store.say('a', '甲', 'tell')
      const other = store.say('a', '别的话', 'tell')
      expect(store.sent.map((each) => [each.text, each.state])).toEqual([['甲', 'failed'], ['别的话', 'going']])
      expect(tellCommission).toHaveBeenLastCalledWith('c1', '别的话', expect.anything())
      await other
      const same = store.say('a', '甲', 'tell')
      expect(store.sent.filter((each) => each.state !== 'back').map((each) => [each.text, each.state])).toEqual([['别的话', 'there'], ['甲', 'going']])
      asked.give({ state: 'not_taken' } as never)
      await same
      expect(vi.mocked(tellCommission).mock.calls.map((call) => call[1])).toEqual(['甲', '别的话', '甲'])
    })
    describe('while the host is asked about what is said once more', () => {
      let asked = later<never>()
      /** 「甲」 got no reply, and is said again: returns once the host is asked about it, with what waits for that. */
      const again = async (text = '甲', how: 'tell' | 'start' = 'tell') => {
        vi.mocked(settleRequest).mockReset().mockRejectedValueOnce(offline).mockReturnValueOnce(asked.answer)
        await store.say('a', '甲', how)
        await settle()
        if (text !== '甲') store.takeBack(store.sent[0]!.id)
        store.drafts.a = ''
        return { said: store.say('a', text, how) }
      }
      beforeEach(() => { asked = later<never>() })
      it('and so it is where it is said alone, and stands among other words there', async () => {
        const { said } = await again('甲\n乙')
        for (const part of ['甲', '乙']) await store.say('a', part, 'tell')
        asked.give({ state: 'not_taken' } as never)
        await said
        expect(vi.mocked(tellCommission).mock.calls.map((call) => call[1])).toEqual(['甲', '甲\n乙'])
      })
      it.each([['taken', 1], ['not_taken', 2]])('said another time it is that: %s', async (state, times) => {
        const { said } = await again()
        await store.say('a', '甲', 'tell')
        expect(store.sent.filter((each) => each.state !== 'back').map((each) => each.text)).toEqual(['甲'])
        asked.give({ state } as never)
        await said
        expect(tellCommission).toHaveBeenCalledTimes(times)
      })
      it.each([
        ['甲', 'not_taken', '甲', ''], ['甲', 'taken', '', ''], ['甲\n乙', 'taken', '乙', ''],
        ['甲\n乙', 'taken', '乙，还有丙\n丁', '，还有丙\n丁'], ['甲\n乙', 'not_taken', '甲\n乙还有', '还有'],
      ])('taken back, nothing of 「%s」 is sent; %s: only what the host has leaves the input', async (text, state, left, typed) => {
        const { said } = await again(text)
        store.takeBack(store.sent.at(-1)!.id)
        expect(store.drafts.a).toBe(text)
        store.drafts.a += typed
        asked.give({ state } as never)
        await said
        await settle()
        expect(tellCommission).toHaveBeenCalledTimes(1)
        expect([store.drafts.a, store.sent]).toEqual([left, []])
      })
      it.each(['journal', 'host'])('what is said beside it goes to what the first began, as the %s tells', async (teller) => {
        vi.mocked(getSessions).mockResolvedValue(list(row('a', { commission: null })))
        await store.loadSessions()
        vi.mocked(tellCommission).mockReset().mockResolvedValue({ success: true })
        vi.mocked(startCommission).mockReset().mockRejectedValueOnce(offline).mockResolvedValue({ success: true, commission_id: 'c10', run: 2 } as never)
        const { said } = await again('甲\n乙', 'start')
        if (teller === 'journal') {
          // (With the row, as the host tells of it: it is at work.)
          pushed.sessions({ sessions: [row('a', { rev: 40, commission: { id: 'c9', status: 'working' } as SessionRow['commission'] })] })
          pushed.item({ session: 'a', entry: { ...brief(30, '甲'), commission: 'c9', request: vi.mocked(startCommission).mock.calls[0]![2]! } })
          await settle()
          asked.give({ state: 'going' } as never)
        } else asked.give({ state: 'taken', commission_id: 'c9', run: 1 } as never)
        vi.mocked(getSessions).mockResolvedValue(list(row('a', { commission: { id: 'c9', status: 'working' } as SessionRow['commission'] })))
        await said
        expect(vi.mocked(tellCommission).mock.calls.map((call) => call.slice(0, 2))).toEqual([['c9', '乙']])
        expect(startCommission).toHaveBeenCalledTimes(1)
        expect(takeBackCommission).not.toHaveBeenCalled()
      })
      it.each([
        ['as it was', '甲', (words: string) => words, '', false], ['with more under it', '甲\n乙', (words: string) => words, '乙', false],
        ['changed', '甲', (words: string) => `${words}改过`, '甲改过', true], ['gone', '甲', () => '', '', true],
      ] as const)('nobody can say, and the host has it after all: what it began goes on where the words are still in the input %s', async (_how, text, edit, left, stopped) => {
        vi.mocked(getSessions).mockResolvedValue(list(row('a', { commission: null })))
        await store.loadSessions()
        vi.mocked(takeBackCommission).mockClear()
        vi.mocked(startCommission).mockReset().mockRejectedValueOnce(offline)
        const { said } = await again(text, 'start')
        asked.give({ state: 'going' } as never)
        await said
        expect(store.drafts.a).toBe(text)
        store.hush('a')
        store.drafts.a = edit(store.drafts.a!)
        vi.mocked(settleRequest).mockResolvedValue({ state: 'taken', commission_id: 'c9', run: 1 } as never)
        await vi.advanceTimersByTimeAsync(3000)
        await settle()
        expect(store.drafts.a).toBe(left)
        expect(vi.mocked(takeBackCommission).mock.calls.map((call) => call[0])).toEqual(stopped ? ['c9'] : [])
        expect(store.sent.map((each) => [each.text, each.state, each.commission])).toEqual(stopped ? [] : [['甲', 'there', 'c9']])
        expect(startCommission).toHaveBeenCalledTimes(1)
      })
      it('also where the list cannot be read by then', async () => {
        vi.mocked(getSessions).mockResolvedValue(list(row('a', { commission: null })))
        await store.loadSessions()
        vi.mocked(tellCommission).mockReset().mockResolvedValue({ success: true })
        vi.mocked(startCommission).mockReset().mockRejectedValueOnce(offline)
        const { said } = await again('甲\n乙', 'start')
        vi.mocked(getSessions).mockRejectedValue(offline)
        asked.give({ state: 'taken', commission_id: 'c9', run: 1 } as never)
        await said
        expect(vi.mocked(tellCommission).mock.calls.map((call) => call.slice(0, 2))).toEqual([['c9', '乙']])
        expect(startCommission).toHaveBeenCalledTimes(1)
      })
      it.each(['c9', 'c10'])('and where that is over already, it begins something of its own; the last there was: %s', async (id) => {
        vi.mocked(getSessions).mockResolvedValue(list(row('a', { commission: null })))
        await store.loadSessions()
        vi.mocked(startCommission).mockReset().mockRejectedValueOnce(offline).mockResolvedValue({ success: true, commission_id: 'c10', run: 2 } as never)
        const { said } = await again('甲\n乙', 'start')
        vi.mocked(getSessions).mockResolvedValue(list(row('a', { commission: { id, status: 'done' } as SessionRow['commission'] })))
        await store.loadSessions()
        asked.give({ state: 'taken', commission_id: 'c9', run: 1 } as never)
        await said
        expect(vi.mocked(startCommission).mock.calls.map((call) => call[1])).toEqual(['甲', '乙'])
        expect(store.sent.at(-1)).toMatchObject({ text: '乙', how: 'start', commission: 'c10' })
      })
      it('taken back, the run it began is stopped, as the journal tells, and none since', async () => {
        vi.mocked(takeBackCommission).mockClear()
        vi.mocked(startCommission).mockReset().mockRejectedValueOnce(offline)
        vi.mocked(settleRequest).mockReset().mockRejectedValue(offline)
        await store.say('a', '甲', 'start')
        await settle()
        store.takeBack(store.sent[0]!.id)
        vi.mocked(getSessions).mockResolvedValue(list(row('a', { commission: { id: 'c9', status: 'working', run: 40 } as SessionRow['commission'] })))
        await store.loadSessions()
        pushed.item({ session: 'a', entry: { ...brief(30, '甲'), commission: 'c9', run: 29, request: vi.mocked(startCommission).mock.lastCall![2]! } })
        await settle()
        expect(vi.mocked(takeBackCommission).mock.calls).toEqual([['c9', { run: 29, ...had }]])
      })
    })
    it.each([['taken', ''], ['not_taken', '再称一下']])('on record, and not heard yet, it stays in the input until the host says what became of it: %s', async (state, left) => {
      vi.mocked(settleRequest).mockReset().mockRejectedValue(offline)
      await store.say('a', '再称一下', 'tell')
      await settle()
      store.takeBack(store.sent[0]!.id)
      pushed.item({ session: 'a', entry: { ...brief(30, '再称一下'), request: request(), unheard: true } })
      await settle()
      expect(store.drafts.a).toBe('再称一下')
      vi.mocked(settleRequest).mockResolvedValue({ state } as never)
      await vi.advanceTimersByTimeAsync(3000)
      await settle()
      expect([store.drafts.a, store.sent]).toEqual([left, []])
    })
    it('on record as something nobody was told, it stays in the input, and is sent with what is written under it', async () => {
      for (const under of [false, true]) {
        vi.mocked(tellCommission).mockReset().mockRejectedValueOnce(offline).mockResolvedValue({ success: true })
        const asked = later<never>()
        vi.mocked(settleRequest).mockReset().mockRejectedValueOnce(offline).mockReturnValue(asked.answer)
        await store.say('a', '再称一下', 'tell')
        await settle()
        const number = request()
        store.takeBack(store.sent[0]!.id)
        const said = under ? (store.drafts.a = '', store.say('a', '再称一下\n还有', 'tell')) : null
        pushed.item({ session: 'a', entry: { ...brief(under ? 31 : 30, '再称一下'), request: number, unsaid: true } })
        await settle()
        expect(store.drafts.a).toBe(under ? '' : '再称一下')
        asked.give({ state: 'not_taken' } as never)
        await said
        await vi.advanceTimersByTimeAsync(3000)
        await settle()
        expect(store.sent.filter((each) => each.state !== 'there')).toEqual([])
        expect(store.drafts.a).toBe(under ? '' : '再称一下')
        expect(vi.mocked(tellCommission).mock.calls.slice(1).map((call) => call[1])).toEqual(under ? ['再称一下\n还有'] : [])
        store.drafts.a = ''
      }
    })
    it('only what was put back leaves the input, and nothing that was changed since or merely reads the same', async () => {
      for (const [written, after] of [
        ['再称一下\n别的\n再称一下', '再称一下\n别的'], ['再称一下\n别的\n再称一下\n还有', '再称一下\n别的\n还有'], ['再称一下\n别的\n再称两下', '再称一下\n别的\n再称两下'],
      ] as const) {
        vi.mocked(tellCommission).mockReset().mockRejectedValueOnce(offline)
        vi.mocked(settleRequest).mockRejectedValueOnce(offline).mockResolvedValueOnce({ state: 'taken' })
        await store.say('a', '再称一下', 'tell')
        await settle()
        store.drafts.a = '再称一下\n别的'
        store.takeBack(store.sent[0]!.id)
        store.drafts.a = written
        await vi.advanceTimersByTimeAsync(3000)
        await settle()
        expect([store.sent, store.drafts.a]).toEqual([[], after])
      }
    })
    it('several that were put back leave it one after the other', async () => {
      vi.mocked(tellCommission).mockReset().mockRejectedValueOnce(offline).mockRejectedValueOnce(offline)
      vi.mocked(settleRequest).mockRejectedValue(offline)
      await store.say('a', '甲', 'tell')
      await store.say('a', '乙', 'tell')
      await settle()
      for (const each of [...store.sent]) store.takeBack(each.id)
      expect(store.drafts.a).toBe('甲\n乙')
      vi.mocked(settleRequest).mockReset().mockResolvedValue({ state: 'taken' })
      await vi.advanceTimersByTimeAsync(3000)
      await settle()
      expect([store.sent, store.drafts.a]).toEqual([[], ''])
    })
    it('any other request is asked about for as long as it takes', async () => {
      vi.mocked(settleRequest).mockReset().mockRejectedValueOnce(offline).mockResolvedValueOnce({ state: 'going' }).mockResolvedValueOnce({ state: 'taken', stopped: false })
      const heardOf = vi.fn()
      void store.whenKnown('n-1', 'c1').then(heardOf)
      for (let tries = 0; tries < 3; tries += 1) {
        expect(heardOf).not.toHaveBeenCalled()
        await vi.advanceTimersByTimeAsync(3000)
        await settle()
      }
      expect(heardOf).toHaveBeenCalledWith({ state: 'taken', stopped: false })
      await vi.advanceTimersByTimeAsync(9000)
      expect(settleRequest).toHaveBeenCalledTimes(3)
    })
    it('wanted back, it does not stay in the input once it turns out to be said', async () => {
      vi.mocked(settleRequest).mockRejectedValueOnce(offline).mockResolvedValueOnce({ state: 'taken' })
      store.drafts.a = '先前写的'
      await store.say('a', '再称一下', 'tell')
      await settle()
      store.takeBack(store.sent[0]!.id)
      expect(store.drafts.a).toBe('先前写的\n再称一下')
      await vi.advanceTimersByTimeAsync(3000)
      await settle()
      expect([store.sent, store.drafts.a]).toEqual([[], '先前写的'])
    })
    it('work that was handed over so goes by what the host made of it', async () => {
      vi.mocked(tellCommission).mockReset().mockResolvedValue({ success: true })
      vi.mocked(startCommission).mockRejectedValueOnce(offline)
      vi.mocked(settleRequest).mockResolvedValueOnce({ state: 'taken', commission_id: 'c7', run: 4 })
      await store.say('a', '排一下', 'start')
      await settle()
      expect(settleRequest).toHaveBeenCalledWith(vi.mocked(startCommission).mock.lastCall![2], undefined)
      expect(store.sent).toMatchObject([{ state: 'there', commission: 'c7', run: 4 }])
    })
  })
  it('says why it was not begun, also where it was written down by then', async () => {
    pushed.open()
    for (const [at, code] of ['no_room', 'switched_off', 'not_taking_work'].entries()) {
      const reply = later<never>()
      vi.mocked(startCommission).mockReturnValueOnce(reply.answer)
      const saying = store.say('a', '排一下', 'start')
      pushed.item({ session: 'a', entry: brief(30 + at, '排一下') })
      expect(store.sent).toEqual([])
      const failure = { response: { status: 409, data: { detail: { code } } } }
      reply.fail(failure)
      await saying
      expect(store.sent).toMatchObject([{ text: '排一下', state: 'failed', failure }])
      store.forget(store.sent[0]!.id)
    }
  })
  it('stays where it could not be sent', async () => {
    pushed.open()
    vi.mocked(startCommission).mockRejectedValueOnce({ response: { status: 409 } })
    await store.say('a', '排一下', 'start')
    vi.mocked(getChanges).mockResolvedValue({ entries: [brief(30, '别的')], next: null })
    pushed.gap({})
    await settle()
    expect(store.sent.map((each) => each.state)).toEqual(['failed'])
  })
})

describe('the host is told whether the window is on the screen', () => {
  const visible = () => vi.mocked(openStream).mock.calls.map(([session, , , seen]) => [session, seen])
  const look = (hidden: boolean) => {
    vi.spyOn(document, 'hidden', 'get').mockReturnValue(hidden)
    document.dispatchEvent(new Event('visibilitychange'))
  }
  afterEach(() => { vi.restoreAllMocks() })
  it('by a connection made anew when that changes, from where it was, and only of a conversation that is shown', async () => {
    await store.start()
    look(true)
    look(false)
    expect(visible()).toEqual([[null, true]])
    store.show('a')
    heard = '77'
    look(true)
    look(true)
    look(false)
    expect(visible()).toEqual([[null, true], ['a', true], ['a', false], ['a', true]])
    expect(vi.mocked(openStream).mock.calls.at(-1)![2]).toBe('77')
    store.stop()
    look(true)
    expect(visible()).toHaveLength(4)
  })
  it('and listens where it did until the new one stands: what is being said is not told twice', async () => {
    await store.start()
    store.show('a')
    const closed = () => vi.mocked(openStream).mock.results.map(({ value }) => vi.mocked(value.close).mock.calls.length)
    pushed.open()
    const [, first] = vi.mocked(openStream).mock.calls.map((call) => call[1])
    expect(closed()).toEqual([1, 0])
    look(true)
    // The browser takes it up again by itself meanwhile: that is not the new one.
    first!.open()
    expect(closed()).toEqual([1, 0, 0])
    // Back before the second stood: that one was never listened to.
    look(false)
    expect(closed()).toEqual([1, 0, 1, 0])
    pushed.open()
    expect(closed()).toEqual([1, 1, 1, 0])
    look(true)
    expect(closed()).toEqual([1, 1, 1, 0, 0])
    // Another conversation: nothing of this one is to be heard any more.
    store.show('b')
    expect(closed()).toEqual([1, 1, 1, 1, 1, 0])
    look(false)
    store.stop()
    expect(closed()).toEqual([1, 1, 1, 1, 1, 1, 1])
  })
})

it('reads a conversation anew when something of it went to another one', async () => {
  await store.start()
  store.show('a')
  await settle()
  pushed.open()
  vi.mocked(getOutline).mockClear()
  pushed.removed({ session: 'b' })
  await settle()
  expect(getOutline).not.toHaveBeenCalled()
  pushed.removed({ session: 'a' })
  await settle()
  expect(getOutline).toHaveBeenCalledTimes(1)
})

it('keeps what was typed and not sent when the window is loaded anew', async () => {
  store.drafts.a = '写了一半'
  store.drafts.b = ''
  await nextTick()
  setActivePinia(createPinia())
  expect({ ...useAgencyStore().drafts }).toEqual({ a: '写了一半' })
})

it('asks for those of other programs as well after something was missed, where a page has them', async () => {
  const others = useOutsideStore()
  vi.mocked(getOutside).mockResolvedValue({ sessions: [], abilities: [] } as never)
  await store.start()
  pushed.gap({})
  await vi.advanceTimersByTimeAsync(1000)
  expect(getOutside).not.toHaveBeenCalled()
  await others.load()
  pushed.gap({})
  await vi.advanceTimersByTimeAsync(1000)
  expect(getOutside).toHaveBeenCalledTimes(2)
})

it('asks for them again and again only while they are looked at, and not before the last answer', async () => {
  const others = useOutsideStore()
  const told = { sessions: [], abilities: [] } as never
  vi.mocked(getOutside).mockResolvedValue(told)
  await store.start()
  await others.load()
  // Nothing is pushed any more: once for what may have been missed.
  pushed.lost()
  await vi.advanceTimersByTimeAsync(60_000)
  expect(getOutside).toHaveBeenCalledTimes(2)
  const slow = later<never>()
  vi.mocked(getOutside).mockReturnValueOnce(slow.answer)
  others.showing = true
  await vi.advanceTimersByTimeAsync(60_000)
  expect(getOutside).toHaveBeenCalledTimes(3)
  slow.give(told)
  await vi.advanceTimersByTimeAsync(60_000)
  expect(vi.mocked(getOutside).mock.calls.length).toBeGreaterThan(4)
})

it('asks for the one of them that is shown as well, and for none where none is', async () => {
  const others = useOutsideStore()
  const told = (title: string, missing: boolean) => ({ session: { id: 'o-1', runtime: 'codex', title, missing } }) as never
  vi.mocked(openOutside).mockResolvedValue(told('Fix it', false))
  vi.mocked(getOutsideSession).mockResolvedValue(told('Fixed', true))
  await store.start()
  pushed.lost()
  await vi.advanceTimersByTimeAsync(60_000)
  expect(getOutsideSession).not.toHaveBeenCalled()
  store.show('o-1')
  await others.open('o-1')
  expect(others.rowOf('o-1')).toMatchObject({ title: 'Fix it', missing: false })
  // Renamed and removed over there meanwhile, with nothing pushed that says so.
  await vi.advanceTimersByTimeAsync(4000)
  expect(others.rowOf('o-1')).toMatchObject({ title: 'Fixed', missing: true })
  // Another one is shown: nobody looks at it any more.
  store.show('a')
  const asked = vi.mocked(getOutsideSession).mock.calls.length
  await vi.advanceTimersByTimeAsync(60_000)
  expect(vi.mocked(getOutsideSession).mock.calls.length).toBe(asked)
  // The list is on no screen.
  expect(getOutside).not.toHaveBeenCalled()
})

describe('the one of another program that is shown, while nothing is pushed', () => {
  type Told = Awaited<ReturnType<typeof getOutsideSession>>
  const told = (title: string) => ({ session: { id: 'o-1', runtime: 'codex', title, missing: false } }) as Told
  const asked = () => vi.mocked(getOutsideSession).mock.calls.length
  async function shown() {
    vi.mocked(getOutsideSession).mockReset().mockResolvedValue(told('Fix it'))
    vi.mocked(openOutside).mockReset().mockResolvedValue(told('Fix it'))
    await store.start()
    pushed.lost()
    await vi.advanceTimersByTimeAsync(3000)
    store.show('o-1')
    return useOutsideStore()
  }
  it('is told of also where each answer takes longer than it is until the next time', async () => {
    const others = await shown()
    await others.open('o-1')
    const slow = later<Told>()
    vi.mocked(getOutsideSession).mockReturnValue(slow.answer)
    await vi.advanceTimersByTimeAsync(20_000)
    expect(asked()).toBe(1)
    slow.give(told('Fixed'))
    await settle()
    expect(others.rowOf('o-1')?.title).toBe('Fixed')
    // And asked for again from then on, also after one that failed.
    vi.mocked(getOutsideSession).mockRejectedValueOnce(new Error('offline')).mockResolvedValue(told('Fixed again'))
    await vi.advanceTimersByTimeAsync(8000)
    expect(others.rowOf('o-1')).toMatchObject({ title: 'Fixed again', missing: false })
  })
  it('is not asked for as it is being opened: that tells the newest of it', async () => {
    const others = await shown()
    const slow = later<Told>()
    vi.mocked(openOutside).mockReturnValue(slow.answer)
    const opening = others.open('o-1')
    await vi.advanceTimersByTimeAsync(20_000)
    expect(asked()).toBe(0)
    slow.give(told('Fixed'))
    await opening
    expect(others.rowOf('o-1')?.title).toBe('Fixed')
    await vi.advanceTimersByTimeAsync(4000)
    expect(asked()).toBeGreaterThan(0)
  })
  it('is there no more once the host does not know it, and only then', async () => {
    const others = await shown()
    await others.open('o-1')
    vi.mocked(getOutsideSession).mockRejectedValue({ response: { data: { detail: { code: 'agent_unreachable' } } } })
    await vi.advanceTimersByTimeAsync(4000)
    expect(others.rowOf('o-1')).toMatchObject({ title: 'Fix it', missing: false })
    vi.mocked(getOutsideSession).mockRejectedValue({ response: { data: { detail: { code: 'no_session' } } } })
    await vi.advanceTimersByTimeAsync(4000)
    expect(others.rowOf('o-1')).toMatchObject({ title: 'Fix it', missing: true })
  })
  it('does not come back with an answer from before it was deleted here', async () => {
    const others = await shown()
    await others.open('o-1')
    const slow = later<Told>()
    vi.mocked(getOutsideSession).mockReturnValue(slow.answer)
    await vi.advanceTimersByTimeAsync(4000)
    expect(asked()).toBe(1)
    vi.mocked(deleteOutside).mockResolvedValue({ success: true })
    vi.mocked(getOutside).mockResolvedValue({ sessions: [], abilities: [] } as never)
    await others.remove('o-1')
    slow.give(told('Fix it'))
    await settle()
    expect(others.rowOf('o-1')).toBeNull()
  })
})
