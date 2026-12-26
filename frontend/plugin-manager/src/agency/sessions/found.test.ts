// @vitest-environment happy-dom
/** Looking for what was said, as the user types and the host answers in any order; and what is over since it was last looked at. */
import { createApp, defineComponent, effectScope, nextTick, ref } from 'vue'
import type { EffectScope } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import fixture from '../fixtures/sessions.json'
import { findSaid } from '../journal/client'
import type { FoundList, FoundSession, SessionRow } from '../journal/types'
import { useFound } from './found'
import { overSince, useNotice } from './notice'

vi.mock('../journal/client', () => ({ findSaid: vi.fn() }))
vi.mock('../sprites', () => ({ spriteOf: () => '' }))

const place = (entry: string, at = 1) => ({ commission: 'c', entry, turn: 't', cursor: 1, at, what: 'reply' as const, from: '' as const, pieces: [] })
const one = (session: string, total = 1): FoundSession => ({ session, total, places: [place(`${session}:1`)], who: null, theirs: null })
const answer = (found: FoundSession[], more: Partial<FoundList> = {}): FoundList => ({ found, next: null, whole: true, ...more })
const asked = vi.mocked(findSaid)
const names = (all: FoundSession[]) => all.map((each) => each.session)

let scope: EffectScope
const typed = ref('')
let said: ReturnType<typeof useFound>
const type = async (words: string, wait = 300) => { typed.value = words; await nextTick(); await vi.advanceTimersByTimeAsync(wait) }
beforeEach(() => {
  vi.useFakeTimers()
  asked.mockReset()
  typed.value = ''
  scope = effectScope()
  said = scope.run(() => useFound(() => typed.value))!
})
afterEach(() => { scope.stop(); vi.useRealTimers() })

describe('what was said', () => {
  it('is asked for once the user stops typing, and not for nothing', async () => {
    asked.mockResolvedValue(answer([one('a')]))
    await type('清', 100)
    await type(' 清单 ')
    expect(asked.mock.calls).toEqual([['清单']])
    expect([names(said.found.value), said.state.value]).toEqual([['a'], 'done'])
    await type('  ')
    expect([said.found.value, said.state.value, asked.mock.calls.length]).toEqual([[], 'idle', 1])
  })
  it('is not taken from an answer to other words', async () => {
    let late!: (value: FoundList) => void
    asked.mockReturnValueOnce(new Promise((give) => { late = give })).mockResolvedValueOnce(answer([one('b')]))
    await type('first')
    await type('second')
    late(answer([one('a')]))
    await vi.advanceTimersByTimeAsync(0)
    expect(names(said.found.value)).toEqual(['b'])
  })
  it('is asked for again while not all was looked through, and keeps what was read on to meanwhile', async () => {
    asked.mockResolvedValueOnce(answer([one('a')], { whole: false, next: 1 }))
    await type('清单')
    expect(said.state.value).toBe('reading')
    asked.mockResolvedValueOnce(answer([one('b')]))
    await said.more()
    expect(names(said.found.value)).toEqual(['a', 'b'])
    asked.mockResolvedValueOnce(answer([one('a', 2)], { next: 1 })).mockResolvedValueOnce(answer([one('b')], { next: 2 }))
    await vi.advanceTimersByTimeAsync(1500)
    expect([names(said.found.value), said.next.value, said.state.value]).toEqual([['a', 'b'], 2, 'done'])
  })
  it('can be read on in where the end was when more was found since', async () => {
    // What the host has of it, as it looks through more; two at a time.
    let there = ['a', 'b', 'c', 'd']
    let whole = false
    asked.mockImplementation(async (_words, { offset = 0 } = {}) =>
      answer(there.slice(offset, offset + 2).map((name) => one(name)), { whole, next: offset + 2 < there.length ? offset + 2 : null }))
    await type('清单')
    await said.more()
    expect([names(said.found.value), said.next.value]).toEqual([['a', 'b', 'c', 'd'], null])
    // One in the midst of what was read on to, and some after it.
    there = ['a', 'b', 'new', 'c', 'd', 'e', 'f']
    await vi.advanceTimersByTimeAsync(1500)
    expect([names(said.found.value), said.next.value]).toEqual([['a', 'b', 'new', 'c'], 4])
    // What was said in one is there no more: nor is it here, and not all there is is read for that.
    there = ['a', 'new', 'c', 'd', 'e', 'f']
    asked.mockClear()
    await vi.advanceTimersByTimeAsync(1500)
    expect([names(said.found.value), said.next.value, asked.mock.calls.length]).toEqual([['a', 'new', 'c', 'd'], 4, 2])
    whole = true
    await said.more()
    expect([names(said.found.value), said.next.value]).toEqual([there, null])
  })
  it('tells more places of one session each time, for as long as there are any, and keeps them while it goes on', async () => {
    const places = [5, 4, 3, 2, 1].map((at) => place(`a:${at}`, at))
    let whole = false
    asked.mockImplementation(async (_words, { session, offset = 0 } = {}) =>
      answer([{ ...one('a', 5), places: session ? places.slice(offset, offset + 2) : places.slice(0, 1) }].filter((each) => each.places.length), { whole }))
    const shown = () => [said.found.value[0]!.places.map((each) => each.at), said.found.value[0]!.total]
    await type('清单')
    expect(shown()).toEqual([[5], 5])
    await said.further('a')
    expect(shown()).toEqual([[5, 4, 3], 5])
    whole = true
    await vi.advanceTimersByTimeAsync(1500)
    expect([shown(), said.state.value]).toEqual([[[5, 4, 3], 5], 'done'])
    await said.further('a')
    expect(shown()).toEqual([[5, 4, 3, 2, 1], 5])
    // Asked for twice at once, it goes on twice, and leaves none out.
    said.found.value = [{ ...one('a', 5), places: places.slice(0, 1) }]
    await Promise.all([said.further('a'), said.further('a')])
    expect(shown()).toEqual([[5, 4, 3, 2, 1], 5])
    // Counted as there and gone since: nothing is offered that does not come.
    said.found.value = [{ ...said.found.value[0]!, total: 6 }]
    await said.further('a')
    expect(shown()).toEqual([[5, 4, 3, 2, 1], 5])
  })
  it('is asked for anew, read on in and opened one after the other, each from what the one before left', async () => {
    // Two sessions at a time, and two places; every answer is given by hand.
    let there = ['a', 'b', 'c', 'd', 'e', 'f']
    const places = (session: string) => [6, 5, 4, 3, 2, 1].map((at) => place(`${session}:${at}`, at))
    const given: { of: string; come: () => void }[] = []
    asked.mockImplementation((_words, { session, offset = 0 } = {}) => new Promise((give) => {
      given.push({ of: `${session ?? ''}${offset}`, come: () => {
        const found = session ? [{ ...one(session, 6), places: places(session).slice(offset, offset + 2) }].filter((each) => each.places.length)
          : there.slice(offset, offset + 2).map((name) => ({ ...one(name, 6), places: places(name).slice(0, 1) }))
        give(answer(found, { whole: false, next: !session && offset + 2 < there.length ? offset + 2 : null }))
      } })
    }))
    /** What is asked for by now, which is one thing at a time, is answered. */
    const come = async () => {
      expect(given).toHaveLength(1)
      const { of, come: answered } = given.pop()!
      answered()
      await vi.advanceTimersByTimeAsync(0)
      return of
    }
    const all = async () => {
      const of: string[] = []
      for (await vi.advanceTimersByTimeAsync(0); given.length;) of.push(await come())
      return of
    }
    const shown = () => said.found.value.map((each) => `${each.session}${each.places.length}`)
    await type('清单')
    void said.further('a')
    expect(await all()).toEqual(['0', 'a1'])
    expect(shown()).toEqual(['a3', 'b1'])
    // It is under way anew, and has the first two, as the user reads on in both: that waits.
    await vi.advanceTimersByTimeAsync(1500)
    expect(await come()).toBe('0')
    void said.more()
    void said.further('b')
    expect(await all()).toEqual(['a1', '2', 'b1'])
    expect([shown(), said.next.value, said.state.value]).toEqual([['a3', 'b3', 'c1', 'd1'], 4, 'reading'])
    // The other way round: what they read on to is on its way as it is time to ask anew, and one came in at the front meanwhile.
    void said.more()
    there = ['new', ...there]
    await vi.advanceTimersByTimeAsync(1500)
    const [first, ...anew] = await all()
    expect([first, anew.slice(0, 3)]).toEqual(['4', ['0', '2', '4']])
    expect([shown(), said.next.value]).toEqual([['new1', 'a3', 'b3', 'c1', 'd1', 'e1'], 6])
    void said.more()
    await all()
    expect([shown(), said.next.value]).toEqual([['new1', 'a3', 'b3', 'c1', 'd1', 'e1', 'f1'], null])
  })
  it('has none left out that was found since between the places that were shown', async () => {
    let there = [10, 9, 8, 4]
    let whole = false
    asked.mockImplementation(async (_words, { session, offset = 0 } = {}) => {
      const places = there.map((at) => place(`a:${at}`, at))
      return answer([{ ...one('a', there.length), places: session ? places.slice(offset, offset + 100) : places.slice(0, 3) }].filter((each) => each.places.length), { whole })
    })
    await type('清单')
    await said.further('a')
    expect(said.found.value[0]!.places.map((each) => each.at)).toEqual([10, 9, 8, 4])
    there = [10, 9, 8, 7, 6, 5, 4]
    whole = true
    await vi.advanceTimersByTimeAsync(1500)
    expect([said.found.value[0]!.places.map((each) => each.at), said.state.value]).toEqual([[10, 9, 8, 7, 6, 5, 4], 'done'])
  })
  it('is not read on in with other words than it was found with', async () => {
    asked.mockResolvedValueOnce(answer([one('a')], { next: 1 }))
    await type('first')
    await type('second', 100)
    expect([names(said.found.value), said.next.value, said.state.value]).toEqual([['a'], null, 'asking'])
    await said.more()
    await said.further('a')
    expect(asked).toHaveBeenCalledTimes(1)
    asked.mockResolvedValueOnce(answer([one('b')]))
    await vi.advanceTimersByTimeAsync(300)
    expect(names(said.found.value)).toEqual(['b'])
  })
  it('says why there is no more of it for as long as that is so', async () => {
    asked.mockResolvedValueOnce(answer([one('a', 2)], { next: 1 }))
    await type('清单')
    for (const again of [() => said.more(), () => said.further('a')]) {
      asked.mockRejectedValueOnce(new Error('no room'))
      await again()
      expect(said.failure.value).not.toBeNull()
      asked.mockResolvedValueOnce(answer([one('b')], { next: 2 }))
      await again()
      expect(said.failure.value).toBeNull()
    }
  })
  it('says why it could not be looked through', async () => {
    asked.mockRejectedValueOnce(new Error('no room'))
    await type('清单')
    expect([(said.failure.value as Error).message, said.state.value]).toEqual(['no room', 'done'])
    // What was found for other words is not told as found for these; what was found for these is kept.
    asked.mockResolvedValueOnce(answer([one('a', 2)], { whole: false }))
    await type('first')
    asked.mockRejectedValueOnce(new Error('no room'))
    await vi.advanceTimersByTimeAsync(1500)
    expect([names(said.found.value), said.state.value]).toEqual([['a'], 'done'])
    asked.mockRejectedValueOnce(new Error('no room'))
    await type('second')
    expect([said.found.value, said.state.value, (said.failure.value as Error).message]).toEqual([[], 'done', 'no room'])
    asked.mockResolvedValueOnce(answer([]))
    await type('清单二')
    expect(said.failure.value).toBeNull()
  })
})

describe('what was over before the list was read', () => {
  it('is no news, also where the first reading failed; what comes to be over then is', async () => {
    const shown: string[] = []
    class Told { static permission = 'granted'; onclick = null; close() {} constructor(title: string, { tag }: { tag: string }) { shown.push(`${title} ${tag}`) } }
    vi.stubGlobal('Notification', Told)
    vi.spyOn(document, 'hasFocus').mockReturnValue(false)
    const row = (id: string, status: string, status_rev: number): SessionRow =>
      ({ ...(fixture.sessions[0] as unknown as SessionRow), id: `s-${id}`, commission: { id, title: id, status, status_rev, started_at: 1, by_user: true } })
    const rows = ref<SessionRow[]>([])
    const read = ref<number | null>(null)
    const app = createApp(defineComponent({ setup: () => { useNotice(() => rows.value, () => read.value, { t: (key: string) => key }, () => {}); return () => null } }))
    app.mount(document.createElement('div'))
    window.dispatchEvent(new Event('focus'))
    await nextTick()
    rows.value = [row('a', 'done', 90), row('b', 'working', 91)]
    read.value = 100
    await nextTick()
    expect(shown).toEqual([])
    // From here on it goes by what it is told, whether the list can be read or not.
    read.value = null
    rows.value = [row('a', 'done', 90), row('b', 'done', 110)]
    await nextTick()
    expect(shown).toEqual(['rail.notice.over.done neko-agency:b:110'])
    // Also of what nothing was heard of: it goes by where the list was as it was read first, and not by where it is now.
    read.value = 300
    rows.value = [row('b', 'done', 110), row('c', 'done', 200), row('d', 'done', 50)]
    await nextTick()
    expect(shown.slice(1)).toEqual(['rail.notice.over.done neko-agency:c:200'])
    app.unmount()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })
})

describe('what is over', () => {
  const row = (id: string, status: string, status_rev: number, more: Partial<SessionRow['commission'] & object> = {}): SessionRow =>
    ({ ...(fixture.sessions[0] as unknown as SessionRow), id: `s-${id}`, commission: { id, title: id, status, status_rev, started_at: 1, by_user: true, ...more } })
  it('is told of once, as it came to be so, and only of what the user handed over here', () => {
    const ended = new Map<string, number>()
    /** The list was first read as it was at 100. */
    const told = (...rows: SessionRow[]) => overSince(ended, rows, 100).map(({ row: { commission }, how }) => [commission!.id, how])
    // What was over by then is no news; what came to be over as the list was put together is.
    expect(told(row('a', 'working', 90), row('b', 'queued', 0), row('c', 'waiting_user', 95), row('d', 'working', 96, { by_user: false }), row('e', 'done', 100), row('f', 'done', 101))).toEqual([['f', 'done']])
    const after = [row('a', 'done', 110), row('b', 'failed', 111), row('c', 'blocked', 112), row('d', 'done', 113, { by_user: false }), row('e', 'done', 100)]
    expect(told(...after)).toEqual([['a', 'done'], ['b', 'failed'], ['c', 'stuck']])
    expect(told(...after)).toEqual([])
    // Taken up again, it is over once more: the same way or another, and seen at work in between or not.
    expect(told(row('b', 'working', 120))).toEqual([])
    expect(told(row('b', 'failed', 121))).toEqual([['b', 'failed']])
    expect(told(row('b', 'failed', 123))).toEqual([['b', 'failed']])
    expect(told(row('b', 'done', 125))).toEqual([['b', 'done']])
    // How it was before that, which comes only now, is no news, nor is it afterwards that it is as it was.
    expect(told(row('b', 'working', 124), row('b', 'failed', 123), row('b', 'done', 125))).toEqual([])
    // What the user stopped themselves is none either, nor how it stood before that.
    expect(told(row('c', 'cancelled', 130), row('c', 'blocked', 129))).toEqual([])
    // One that left changes to be decided on is not stuck, whatever the ledger has it as.
    expect(told(row('g', 'blocked', 126, { left_changes: true }))).toEqual([['g', 'changes']])
    // Changes left by one before it are not its own, and one whose kind cannot be started is stuck whatever it left.
    expect(told({ ...row('h', 'blocked', 127), tree: 'kept' }, row('i', 'blocked', 128, { left_changes: true, stuck_on_runtime: { wanted: 'codex', reason: '' } }))).toEqual([['h', 'stuck'], ['i', 'stuck']])
    // One that came and went while nothing could be read is; one that comes into the list and was over before it was first read is not.
    expect(told(row('new', 'done', 131), row('old', 'failed', 99))).toEqual([['new', 'done']])
  })
})
