/** How long nothing was heard of a familiar at work, out of what is on record. */
import { describe, expect, it } from 'vitest'
import { LONG_STEP, QUIET, stillOf } from './still'
import type { JournalEntry } from './types'

const START = 1000
let cursor = 0
const put = (type: string, at: number, more = {}) => ({ type, id: `x:${++cursor}`, cursor, rev: cursor, at, turn: 't', commission: 'x', ...more }) as unknown as JournalEntry
const step = (at: number, ended_at: number | null = null, more = {}) => put('tool', at, { state: ended_at === null ? 'running' : 'ok', ended_at, tool_kind: 'shell', ...more })
/** `now` is so many seconds after its last sign, `at`. */
const after = (at: number, seconds: number, entries: JournalEntry[], more = {}) => stillOf(entries, { since: START, now: at + seconds, ...more })

describe('nothing is heard of it', () => {
  it('is said from a minute and a half on, in whole minutes', () => {
    const entries = [put('turn', START), put('reply', START + 50)]
    expect(after(START + 50, QUIET - 1, entries)).toBeNull()
    expect(after(START + 50, QUIET, entries)).toEqual({ kind: 'quiet', minutes: 1 })
    expect(after(START + 50, 185, entries)).toEqual({ kind: 'quiet', minutes: 3 })
  })
  it('counts from when it was sent to work, or was answered, where nothing came since', () => {
    // The turn is as old as the first word that waited for it.
    expect(after(START, QUIET - 1, [put('turn', 1), put('brief', 1)])).toBeNull()
    expect(after(START, 120, [])).toEqual({ kind: 'quiet', minutes: 2 })
    expect(after(START, QUIET - 1, [put('ask', 10, { state: 'answered' })])).toBeNull()
  })
  it('counts from the end of what it did last, and from the last word that was heard', () => {
    expect(after(START + 300, QUIET - 1, [step(START + 5, START + 300)])).toBeNull()
    expect(after(START + 300, QUIET - 1, [put('thinking', START + 5, { ended_at: START + 300 })])).toBeNull()
    expect(after(START + 300, QUIET - 1, [put('reply', START + 5)], { heard: START + 300 })).toBeNull()
    expect(after(START + 300, QUIET, [put('reply', START + 5)], { heard: START + 300 })).toEqual({ kind: 'quiet', minutes: 1 })
  })
  it('goes on being so whatever the user says to it, and not where it says something of itself', () => {
    const reply = put('reply', START + 10)
    expect(after(START + 10, 200, [reply, put('brief', START + 190)])).toEqual({ kind: 'quiet', minutes: 3 })
    expect(after(START + 10, 200, [reply, put('notice', START + 190)])).toBeNull()
  })
})

describe('in the midst of a step', () => {
  it('it is not that nothing is heard: it is said how long the step takes, and later', () => {
    const entries = [put('reply', START + 1), step(START + 10)]
    expect(after(START + 10, LONG_STEP - 1, entries)).toBeNull()
    expect(after(START + 10, LONG_STEP, entries)).toEqual({ kind: 'step', minutes: 3 })
    expect(after(START + 10, 500, entries)).toEqual({ kind: 'step', minutes: 8 })
  })
  it('it is so also where another was done meanwhile, and the last that began is meant', () => {
    const [long, done] = [step(START + 10), step(START + 20, START + 400)]
    expect(after(START + 400, LONG_STEP - 1, [long, done])).toBeNull()
    expect(after(START + 400, LONG_STEP, [long, done])).toEqual({ kind: 'step', minutes: 9 })
    expect(after(START + 200, LONG_STEP, [long, step(START + 200)])).toEqual({ kind: 'step', minutes: 3 })
  })
  it('the time the questions about it were open is not counted, nor that of one before it', () => {
    // Asked for twenty minutes; it went on with the answer.
    const waited = [step(START - 1200), put('ask', START - 1199, { state: 'answered', ended_at: START })]
    expect(after(START, LONG_STEP, waited)).toEqual({ kind: 'step', minutes: 3 })
    // Asked in its midst (by a helper it started, say): what it ran before that counts.
    const midst = [step(START - 1210), put('ask', START - 10, { state: 'answered', ended_at: START })]
    expect(after(START, 200, midst)).toEqual({ kind: 'step', minutes: 23 })
    // Twice, for ten minutes and for ten seconds; as well where it is not here yet that the last is answered.
    for (const ended_at of [START, null]) {
      const twice = [step(START - 1210), put('ask', START - 1000, { state: 'answered', ended_at: START - 400 }), put('ask', START - 10, { state: 'answered', ended_at })]
      expect(after(START, 200, twice)).toEqual({ kind: 'step', minutes: 13 })
    }
    const before = [put('ask', START - 5, { state: 'answered', ended_at: START }), step(START + 60)]
    expect(after(START + 60, LONG_STEP, before)).toEqual({ kind: 'step', minutes: 3 })
    // That something else of its session changed meanwhile did not begin the step anew, whatever was asked before it.
    expect(stillOf([put('ask', START - 5, { state: 'answered', ended_at: START }), step(START)], { since: START + 300, now: START + 600 })).toEqual({ kind: 'step', minutes: 10 })
  })
})
