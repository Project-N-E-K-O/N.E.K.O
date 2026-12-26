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
    asked.mockResolvedValueOnce(answer([one('c')], { next: 1 })).mockResolvedValueOnce(answer([one('a', 2)], { next: 2 })).mockResolvedValueOnce(answer([one('b')], { next: 3 }))
    await vi.advanceTimersByTimeAsync(1500)
    expect([names(said.found.value), said.next.value, said.state.value]).toEqual([['c', 'a', 'b'], 3, 'done'])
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
    expect([names(said.found.value), said.next.value]).toEqual([['a', 'b', 'new', 'c', 'd', 'e'], 6])
    await said.more()
    expect([names(said.found.value), said.next.value]).toEqual([['a', 'b', 'new', 'c', 'd', 'e', 'f'], null])
    // What was said in one is there no more: nor is it here.
    there = ['a', 'new', 'c', 'd', 'e', 'f']
    whole = true
    await vi.advanceTimersByTimeAsync(1500)
    expect([names(said.found.value), said.next.value, said.state.value]).toEqual([there, null, 'done'])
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
    // Asked for twice at once, the second time brings nothing: there may be more all the same.
    said.found.value = [{ ...one('a', 5), places: places.slice(0, 1) }]
    await Promise.all([said.further('a'), said.further('a')])
    expect(shown()).toEqual([[5, 4, 3], 5])
    await said.further('a')
    // Counted as there and gone since: nothing is offered that does not come.
    said.found.value = [{ ...said.found.value[0]!, total: 6 }]
    await said.further('a')
    expect(shown()).toEqual([[5, 4, 3, 2, 1], 5])
  })
  it('loses nothing the user reads on to while it is asked for anew', async () => {
    // Two sessions at a time, and two places; every answer is given by hand.
    const there = ['a', 'b', 'c', 'd', 'e', 'f']
    const places = (session: string) => [6, 5, 4, 3, 2, 1].map((at) => place(`${session}:${at}`, at))
    const given: (() => void)[] = []
    asked.mockImplementation((_words, { session, offset = 0 } = {}) => new Promise((give) => {
      const found = session ? [{ ...one(session, 6), places: places(session).slice(offset, offset + 2) }].filter((each) => each.places.length)
        : there.slice(offset, offset + 2).map((name) => ({ ...one(name, 6), places: places(name).slice(0, 1) }))
      given.push(() => give(answer(found, { whole: false, next: !session && offset + 2 < there.length ? offset + 2 : null })))
    }))
    const come = async (answered = given.shift()) => { answered?.(); await vi.advanceTimersByTimeAsync(0) }
    const all = async () => { while (given.length) await come() }
    const shown = () => said.found.value.map((each) => `${each.session}${each.places.length}`)
    await type('清单')
    await all()
    void said.further('a')
    await all()
    expect(shown()).toEqual(['a3', 'b1'])
    // Asked for anew, it has the first two, and asks for the other places of the first: the user reads on in both meanwhile.
    await vi.advanceTimersByTimeAsync(1500)
    await come()
    const anew = given.shift()
    const onwards = [said.more(), said.further('b')]
    await all()
    await Promise.all(onwards)
    expect(shown()).toEqual(['a3', 'b3', 'c1', 'd1'])
    await come(anew)
    await all()
    expect([shown(), said.next.value, said.state.value]).toEqual([['a3', 'b3', 'c1', 'd1'], 4, 'reading'])
    // The other way round: what they asked for is on its way as it is asked for anew, and comes last.
    const onward = said.more()
    const late = given.shift()
    await vi.advanceTimersByTimeAsync(1500)
    await all()
    expect(shown()).toEqual(['a3', 'b3', 'c1', 'd1'])
    await come(late)
    await onward
    expect([shown(), said.next.value]).toEqual([['a3', 'b3', 'c1', 'd1', 'e1', 'f1'], null])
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
    // What came for the places as they were before does not go behind those that are there now.
    let late!: (value: FoundList) => void
    said.found.value = [{ ...one('a', 7), places: [place('a:10', 10)] }]
    asked.mockReturnValueOnce(new Promise((give) => { late = give }))
    const more = said.further('a')
    said.found.value = [{ ...one('a', 7), places: [place('a:10', 10)] }]
    late(answer([{ ...one('a', 4), places: [place('a:4', 4)] }]))
    await more
    expect(said.found.value[0]!.places.map((each) => each.at)).toEqual([10, 9, 8, 7, 6, 5, 4])
  })
  it('goes on where more was said since all was looked through, whatever is asked for then', async () => {
    for (const [at, onwards] of [() => said.more(), () => said.further('a')].entries()) {
      asked.mockReset()
      asked.mockResolvedValueOnce(answer([one('a', 2)], { next: 1 }))
      await type(`清单 ${at}`)
      expect(said.state.value).toBe('done')
      asked.mockResolvedValueOnce(answer([{ ...one('a', 2), places: [place('a:2')] }], { whole: false }))
      await onwards()
      expect(said.state.value).toBe('reading')
      asked.mockResolvedValue(answer([one('new'), { ...one('a', 2), places: [place('a:1'), place('a:2')] }]))
      await vi.advanceTimersByTimeAsync(1500)
      expect([names(said.found.value), said.state.value]).toEqual([['new', 'a'], 'done'])
    }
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
    const row = (id: string, status: string): SessionRow =>
      ({ ...(fixture.sessions[0] as unknown as SessionRow), id: `s-${id}`, last_active_at: Date.now() / 1000, commission: { id, title: id, status, started_at: 1, by_user: true } })
    const rows = ref<SessionRow[]>([])
    const read = ref(false)
    const app = createApp(defineComponent({ setup: () => { useNotice(() => rows.value, () => read.value, { t: (key: string) => key }, () => {}); return () => null } }))
    app.mount(document.createElement('div'))
    window.dispatchEvent(new Event('focus'))
    await nextTick()
    rows.value = [row('a', 'done'), row('b', 'working')]
    read.value = true
    await nextTick()
    expect(shown).toEqual([])
    // From here on it goes by what it is told, whether the list can be read or not.
    read.value = false
    rows.value = [row('a', 'done'), row('b', 'done')]
    await nextTick()
    expect(shown).toEqual(['rail.notice.over.done neko-agency:b'])
    app.unmount()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })
})

describe('what is over', () => {
  const row = (id: string, status: string, more: Partial<SessionRow['commission'] & object> = {}, at = 0): SessionRow =>
    ({ ...(fixture.sessions[0] as unknown as SessionRow), id: `s-${id}`, last_active_at: at, commission: { id, title: id, status, started_at: 1, by_user: true, ...more } })
  const told = (before: Map<string, string>, ...rows: SessionRow[]) => overSince(before, rows, 1000).map(({ row: { commission }, how }) => [commission!.id, how])
  it('is told of once, as it came to be so, and only of what the user handed over here', () => {
    const before = new Map<string, string>()
    expect(told(before, row('a', 'working'), row('b', 'queued'), row('c', 'waiting_user'), row('d', 'working', { by_user: false }), row('e', 'done'))).toEqual([])
    const after = [row('a', 'done'), row('b', 'failed'), row('c', 'blocked'), row('d', 'done'), row('e', 'done')]
    expect(told(before, ...after)).toEqual([['a', 'done'], ['b', 'failed'], ['c', 'stuck']])
    expect(told(before, ...after)).toEqual([])
    // Taken up again, it is over once more. What the user stopped themselves is no news.
    expect(told(before, row('b', 'working'), row('a', 'cancelled'))).toEqual([])
    expect(told(before, row('b', 'done'))).toEqual([['b', 'done']])
    // What it was stuck on came to an end without it: that is news again, and once.
    expect(told(before, row('c', 'done'))).toEqual([['c', 'done']])
    expect(told(before, row('c', 'done'))).toEqual([])
    // One that came and went between two looks is; one that comes into the list and was over long ago is not.
    expect(told(before, row('new', 'done', {}, 990), row('old', 'done', {}, 100))).toEqual([['new', 'done']])
  })
})
