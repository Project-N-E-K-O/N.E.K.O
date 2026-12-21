/**
 * The journal: how entries become turns, how what is pushed is put in place, how older turns are read.
 * The fixtures are what the host is to answer (docs/design/nekopower-agency/03-session-journal-and-stream.md).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import builtin from '../fixtures/journal-builtin.json'
import dsh from '../fixtures/journal-dsh.json'
import stream from '../fixtures/stream.json'
import { changesOf, onlyChanged } from './changes'
import { getJournal, getOutline } from './client'
import { languageOf, piecesOf } from './highlight'
import { isBetween, openJournal } from './journal'
import { countSteps, namedKinds, spanOf, turnView } from './turns'
import type { DeltaEvent, EntryEvent, JournalEntry, ToolEntry, TurnOutline } from './types'

vi.mock('./client', () => ({ getJournal: vi.fn(), getOutline: vi.fn() }))
const entriesOf = (file: { entries: unknown[] }) => structuredClone(file.entries) as JournalEntry[]
const turnOf = (entries: JournalEntry[], commission: string) => {
  const head = entries.find((entry) => entry.type === 'turn' && entry.commission === commission)!
  return { id: head.id, mine: entries.filter((entry) => entry.turn === head.id) }
}
const view = (entries: JournalEntry[], commission: string) => {
  const { id, mine } = turnOf(entries, commission)
  return turnView(id, mine, [], null, true)
}

describe('a turn', () => {
  it('gathers what lies between two replies into one process, and keeps the replies out of it', () => {
    const turn = view(entriesOf(dsh), 'c-1')
    expect(turn.briefs.map((brief) => brief.from)).toEqual(['character'])
    expect(turn.pieces.map((piece) => piece.kind)).toEqual(['process', 'reply'])
    expect(turn.end).toBe('done')
  })

  it('splits the process where the user put in a word, and lists each kind of entry somewhere', () => {
    const turn = view(entriesOf(builtin), 'c-5')
    expect(turn.pieces.map((piece) => piece.kind)).toEqual(['process', 'brief', 'who', 'process', 'reply'])
    const first = turn.pieces[0]!
    expect(first.kind === 'process' && first.steps.map((step) => step.type)).toEqual([
      'thinking', 'plan', 'tool', 'tool', 'notice', 'tool', 'tool', 'ask', 'tool', 'tool',
    ])
    expect(turn.artifacts.map((item) => item.name)).toEqual(['风力.md', '周末风力图.png'])
  })

  it('says who goes on after a word in between: once, however many words there were, and also where only drafts follow', () => {
    const { id, mine } = turnOf(entriesOf(builtin), 'c-5')
    const at = mine.findIndex((entry, index) => index > 1 && entry.type === 'brief')
    const word = mine[at]!
    const twice = [...mine.slice(0, at + 1), { ...word, id: 'again', cursor: word.cursor + 0.5 }, ...mine.slice(at + 1)]
    expect(turnView(id, twice, [], null, true).pieces.map((piece) => piece.kind)).toEqual(['process', 'brief', 'brief', 'who', 'process', 'reply'])
    // Not heard yet: nobody goes on.
    expect(turnView(id, mine.slice(0, at + 1), [], null, true).pieces.map((piece) => piece.kind)).toEqual(['process', 'brief'])
    const writing = turnView(id, mine.slice(0, at + 1), [{ id: 'next', type: 'reply', text: '有雨', at: 9 }], null, true).pieces.slice(2)
    // Named after what it stands before: it stays where it is when the entry takes the place of the draft.
    expect(writing.map((piece) => [piece.kind, piece.id])).toEqual([['who', 'who:next'], ['reply', 'next']])
  })

  it('sums up the files it changed, each once', () => {
    const { id, mine } = turnOf(entriesOf(dsh), 'c-2')
    const edit = mine.find((entry): entry is ToolEntry => entry.type === 'tool' && entry.tool_kind === 'edit')!
    const again = { ...edit, id: 'again', cursor: edit.cursor + 50, files: [{ path: '清单/总表.csv', status: 'modified' as const, added: 3, deleted: 1 }] }
    const files = turnView(id, [...mine, again], [], null, true).files
    expect(files.map((file) => [file.path, file.added, file.deleted])).toEqual([['清单/总表.csv', 6, 2], ['搬家清单.xlsx', null, null]])
  })

  it('says a report where nothing else was said', () => {
    const { id, mine } = turnOf(entriesOf(builtin), 'c-5')
    const quiet = mine.filter((entry) => entry.type !== 'reply')
    const last = turnView(id, quiet, [], null, true).pieces.pop()!
    expect(last.kind === 'reply' && last.text).toContain('没有雨')
  })
})

describe('the line of a process', () => {
  const steps = (...kinds: [ToolEntry['tool_kind'], string][]) => kinds.map(([tool_kind, subject], at) => ({ type: 'tool', id: `${at}`, tool_kind, subject, at, ended_at: at + 1 }) as ToolEntry)
  it('counts a file once however often it was read, and every command', () => {
    expect(countSteps(steps(['read', 'a'], ['read', 'a'], ['read', 'b'], ['shell', 'x'], ['shell', 'x']))).toEqual([{ kind: 'read', count: 2 }, { kind: 'shell', count: 2 }])
  })
  it('names the three most, the one that came first of as many, and says there is more', () => {
    const { named, more } = namedKinds([{ kind: 'web', count: 1 }, { kind: 'read', count: 4 }, { kind: 'thinking', count: 9 }, { kind: 'shell', count: 2 }, { kind: 'edit', count: 1 }])
    expect(named.map((item) => item.kind)).toEqual(['read', 'shell', 'web'])
    expect(more).toBe(true)
  })
  it('names thinking only where nothing was done', () => {
    expect(namedKinds([{ kind: 'thinking', count: 2 }]).named).toEqual([{ kind: 'thinking', count: 2 }])
  })
  it('has no end while a step goes on', () => {
    const list = steps(['read', 'a'], ['shell', 'b'])
    expect(spanOf(list)).toEqual({ from: 0, to: 2 })
    expect(spanOf([...list, { ...list[1]!, ended_at: null }]).to).toBeNull()
  })
})

describe('an open journal', () => {
  const outline = (at: number, first: number, last: number): TurnOutline => ({
    turn: `t${at}`, commission: `c${at}`, first, last, at, ended_at: at + 1, end: 'done', from: 'user', human: true, brief: `brief ${at}`, steps: 1, kinds: { read: 1 }, failed: 0, has_reply: true, files_changed: 0,
  })
  const turnEntries = (at: number): JournalEntry[] => {
    const base = { turn: `t${at}`, commission: `c${at}`, at }
    return [
      { ...base, type: 'turn', id: `t${at}`, cursor: at * 10, ended_at: at + 1, end: 'done' },
      { ...base, type: 'brief', id: `b${at}`, cursor: at * 10 + 1, from: 'user', human: true, text: `brief ${at}` },
      { ...base, type: 'reply', id: `r${at}`, cursor: at * 10 + 2, text: `reply ${at}` },
    ]
  }
  const all = [1, 2, 3, 4].flatMap(turnEntries)
  beforeEach(() => {
    vi.useFakeTimers()
    vi.mocked(getOutline).mockResolvedValue({ turns: [1, 2, 3, 4].map((at) => outline(at, at * 10, at * 10 + 2)) })
    vi.mocked(getJournal).mockImplementation(async (_session, before = Infinity) => {
      const older = all.filter((entry) => entry.cursor < before)
      const entries = older.slice(-4)
      return { entries: structuredClone(entries), before: older.length > entries.length ? entries[0]!.cursor : null }
    })
  })
  afterEach(() => { vi.useRealTimers(); vi.clearAllMocks() })

  it('has every turn at once, the older ones as their line in the table of contents', async () => {
    const journal = openJournal('s')
    await journal.load()
    expect(journal.turns.value.map((turn) => [turn.id, turn.loaded.value])).toEqual([['t1', false], ['t2', false], ['t3', false], ['t4', true]])
    const skeleton = journal.turns.value[0]!.view.value
    expect(skeleton.briefs[0]!.text).toBe('brief 1')
    expect(skeleton.loaded).toBe(false)
  })

  it('reads a turn where it stands, without what lies between', async () => {
    const journal = openJournal('s')
    await journal.load()
    vi.mocked(getJournal).mockClear()
    await journal.ensure('t1')
    expect(vi.mocked(getJournal).mock.calls).toEqual([['s', 13]])
    const [first, second] = journal.turns.value
    expect(first!.loaded.value).toBe(true)
    expect(second!.loaded.value).toBe(false)
    expect(first!.view.value.pieces).toMatchObject([{ kind: 'reply', text: 'reply 1' }])
  })

  it('may be asked again for a turn that could not be read', async () => {
    const journal = openJournal('s')
    await journal.load()
    vi.mocked(getJournal).mockRejectedValueOnce(new Error('gone'))
    await journal.ensure('t2')
    expect(journal.turns.value[1]!.failed.value).toBe(true)
    await journal.ensure('t2')
    expect(journal.turns.value[1]!.loaded.value).toBe(true)
    expect(journal.turns.value[1]!.failed.value).toBe(false)
  })

  it('puts what is written in the place of what was being written: one block, never two', async () => {
    vi.mocked(getOutline).mockResolvedValue({ turns: [] })
    vi.mocked(getJournal).mockResolvedValue({ entries: entriesOf(dsh), before: null })
    const journal = openJournal('s-xiaodi')
    await journal.load()
    const turn = () => journal.turns.value[journal.turns.value.length - 1]!.view.value
    const replies = () => turn().pieces.filter((piece) => piece.kind === 'reply')
    for (const event of stream) {
      if (event.event === 'delta') journal.add(event.data as DeltaEvent)
      if (event.event === 'item') journal.put((event.data as unknown as EntryEvent).entry)
      await vi.advanceTimersByTimeAsync(60)
      expect(replies().length).toBeLessThanOrEqual(1)
      if (event.event === 'delta' && (event.data as DeltaEvent).type === 'reply') expect(replies()[0]).toMatchObject({ id: 'c-2:260', draft: true })
    }
    expect(replies()[0]).toMatchObject({ id: 'c-2:260', draft: false, text: '厨房的 8 箱已经加进总表，也导出了 `搬家清单.xlsx`。' })
    expect(turn().end).toBe('done')
  })

  it('lets go of pieces that were gathered before their entry came', async () => {
    const journal = openJournal('s')
    await journal.load()
    const delta = (text: string): DeltaEvent => ({ session: 's', entry: 'r5', type: 'reply', turn: 't5', commission: 'c5', text })
    journal.add(delta('half '))
    journal.put({ type: 'reply', id: 'r5', cursor: 52, at: 5, turn: 't5', commission: 'c5', text: 'half ' })
    journal.add(delta('a word'))
    await vi.advanceTimersByTimeAsync(60)
    const last = journal.turns.value[journal.turns.value.length - 1]!.view.value
    expect(last.pieces).toMatchObject([{ kind: 'reply', text: 'half a word', draft: true }])
  })

  it('keeps what happened between turns as a line of its own', async () => {
    vi.mocked(getOutline).mockResolvedValue({ turns: [] })
    vi.mocked(getJournal).mockResolvedValue({ entries: entriesOf(builtin), before: null })
    const journal = openJournal('s-zhencha')
    await journal.load()
    expect(journal.turns.value.map((turn) => isBetween(turn.id))).toEqual([true, true, false, false, false])
  })
})

describe('changes and code', () => {
  it('reads a diff, also one that was cut in the middle', () => {
    const patch = (entriesOf(dsh).find((entry) => entry.type === 'tool' && entry.tool_kind === 'edit') as ToolEntry).files![0]!.patch!
    const lines = onlyChanged(changesOf(patch))
    expect(lines.filter((line) => line.kind === 'add')).toHaveLength(3)
    expect(lines[0]).toEqual({ kind: 'del', no: 28, text: '厨房,待定,,' })
    const cut = changesOf(patch.split('\n').slice(0, 8).join('\n'))
    expect(onlyChanged(cut).map((line) => line.kind)).toEqual(['del', 'add', 'add'])
  })
  it('takes the markup of the colored code apart into text', () => {
    expect(piecesOf('<span class="hljs-title">a <span class="hljs-number">1</span></span> &lt;b&gt;')).toEqual([
      { text: 'a ', class: 'hljs-title' }, { text: '1', class: 'hljs-number' }, { text: ' <b>', class: '' },
    ])
  })
  it('knows a language by its name, its short name, or a file', () => {
    expect([languageOf('py'), languageOf('src/a.vue'), languageOf('清单/总表.csv'), languageOf('')]).toEqual(['python', 'xml', null, null])
  })
})
