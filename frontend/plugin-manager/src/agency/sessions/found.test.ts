/** Looking for what was said, as the user types and the host answers in any order; and what is over since it was last looked at. */
import { effectScope, nextTick, ref } from 'vue'
import type { EffectScope } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import fixture from '../fixtures/sessions.json'
import { findSaid } from '../journal/client'
import type { FoundList, FoundSession, SessionRow } from '../journal/types'
import { useFound } from './found'
import { overSince } from './notice'

vi.mock('../journal/client', () => ({ findSaid: vi.fn() }))
vi.mock('../sprites', () => ({ spriteOf: () => '' }))

const place = (entry: string) => ({ commission: 'c', entry, turn: 't', cursor: 1, at: 1, what: 'reply' as const, from: '' as const, pieces: [] })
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
    asked.mockResolvedValueOnce(answer([one('c'), one('a', 2)]))
    await vi.advanceTimersByTimeAsync(1500)
    expect([names(said.found.value), said.state.value]).toEqual([['c', 'a', 'b'], 'done'])
    // All the places of one take the place of the few there were.
    asked.mockResolvedValueOnce(answer([{ ...one('a', 2), places: [place('a:1'), place('a:2')] }]))
    await said.all('a')
    expect(said.found.value[1]!.places).toHaveLength(2)
  })
  it('says why it could not be looked through', async () => {
    asked.mockRejectedValueOnce(new Error('no room'))
    await type('清单')
    expect([(said.failure.value as Error).message, said.state.value]).toEqual(['no room', 'done'])
    asked.mockResolvedValueOnce(answer([]))
    await type('清单二')
    expect(said.failure.value).toBeNull()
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
    // One that came and went between two looks is; one that comes into the list and was over long ago is not.
    expect(told(before, row('new', 'done', {}, 990), row('old', 'done', {}, 100))).toEqual([['new', 'done']])
  })
})
