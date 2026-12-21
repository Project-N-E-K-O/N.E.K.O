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

  it('says of a file made again after it was deleted that it is there', () => {
    const { id, mine } = turnOf(entriesOf(dsh), 'c-2')
    const edit = mine.find((entry): entry is ToolEntry => entry.type === 'tool' && entry.tool_kind === 'edit')!
    const did = (...steps: [path: string, status: 'added' | 'modified' | 'deleted'][]) => {
      const entries = steps.map(([path, status], at): ToolEntry => ({ ...edit, id: `e${at}`, cursor: at, files: [{ path, status, added: 1, deleted: 0 }] }))
      return turnView(id, entries, [], null, true).files.map((file) => file.status)
    }
    expect(did(['a', 'deleted'], ['a', 'added'])).toEqual(['modified'])
    expect(did(['a', 'added'], ['a', 'deleted'], ['a', 'added'], ['a', 'modified'])).toEqual(['added'])
    expect(did(['a', 'modified'], ['a', 'deleted'])).toEqual(['deleted'])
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
    expect(vi.mocked(getJournal).mock.calls).toEqual([['s', 20]])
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

  /** Turns of any length: `spans` says from which row to which each goes; three rows a page. */
  function host(spans: [turn: number, first: number, last: number, end?: 'done' | null][]) {
    const entries = spans.flatMap(([at, first, last, end = 'done']) => Array.from({ length: last - first + 1 }, (_, index): JournalEntry => {
      const base = { turn: `t${at}`, commission: `c${at}`, at, cursor: first + index }
      return index ? { ...base, type: 'reply', id: `t${at}:${first + index}`, text: `${first + index}` } : { ...base, type: 'turn', id: `t${at}`, ended_at: end ? at : null, end }
    }))
    vi.mocked(getOutline).mockImplementation(async () => ({ turns: spans.map(([at, first, last, end = 'done']) => ({ ...outline(at, first, last), ended_at: end ? at : null, end })) }))
    vi.mocked(getJournal).mockImplementation(async (_session, before = Infinity) => {
      const older = entries.filter((entry) => entry.cursor < before)
      const page = older.slice(-3)
      return { entries: structuredClone(page), before: older.length > page.length ? page[0]!.cursor : null }
    })
  }
  const rowsOf = (journal: ReturnType<typeof openJournal>, turn: string) => journal.turns.value.find((each) => each.id === turn)!.entries.value.map((entry) => entry.cursor)
  const holdOf = (journal: ReturnType<typeof openJournal>, turn: string) => journal.turns.value.find((each) => each.id === turn)!
  const range = (first: number, last: number) => Array.from({ length: last - first + 1 }, (_, at) => first + at)

  it('reads a turn to its beginning, however many pages it has', async () => {
    host([[1, 1, 60], [2, 61, 63]])
    const journal = openJournal('s')
    await journal.load()
    await journal.ensure('t1')
    expect(rowsOf(journal, 't1')).toEqual(range(1, 60))
    expect(holdOf(journal, 't1').loaded.value).toBe(true)
  })

  it('does not take a turn for whole because something of it was pushed before its line was read', async () => {
    host([[1, 1, 9, null]])
    const journal = openJournal('s')
    const loading = journal.load()
    journal.put({ type: 'reply', id: 't1:10', cursor: 10, at: 1, turn: 't1', commission: 'c1', text: '10' })
    await loading
    expect(holdOf(journal, 't1').loaded.value).toBe(false)
    expect(holdOf(journal, 't1').view.value.loaded).toBe(false)
    await journal.ensure('t1')
    expect(rowsOf(journal, 't1')).toEqual(range(1, 10))
  })

  it('reads a turn again that went on while nothing was heard, also where it lies before the page at the end', async () => {
    host([[1, 1, 3, null]])
    const journal = openJournal('s')
    await journal.load()
    expect(holdOf(journal, 't1').loaded.value).toBe(true)
    host([[1, 1, 5], [2, 6, 14]])
    await journal.refresh()
    const first = holdOf(journal, 't1')
    expect(first.loaded.value).toBe(false)
    // What was read stays on the screen until the rest is there.
    expect(first.view.value.loaded).toBe(true)
    await journal.ensure('t1')
    expect(rowsOf(journal, 't1')).toEqual(range(1, 5))
    expect(first.view.value.end).toBe('done')
  })

  it('goes on from what it has: a long turn at work is not read over and over', async () => {
    host([[1, 1, 9, null]])
    const journal = openJournal('s')
    await journal.load()
    await journal.ensure('t1')
    host([[1, 1, 11, null]])
    await journal.refresh()
    expect(holdOf(journal, 't1').loaded.value).toBe(true)
    // Its first entry says how it ended, and stands far up.
    host([[1, 1, 12]])
    await journal.refresh()
    expect(holdOf(journal, 't1').loaded.value).toBe(false)
    await journal.ensure('t1')
    expect(holdOf(journal, 't1').view.value.end).toBe('done')
  })

  it('does not count what is pushed after a gap as joined on until the end was read again', async () => {
    host([[1, 1, 3, null]])
    const journal = openJournal('s')
    await journal.load()
    host([[1, 1, 12, null]])
    const catching = journal.refresh()
    journal.put({ type: 'reply', id: 't1:13', cursor: 13, at: 1, turn: 't1', commission: 'c1', text: '13' })
    await catching
    expect(holdOf(journal, 't1').loaded.value).toBe(false)
    await journal.ensure('t1')
    expect(rowsOf(journal, 't1')).toEqual(range(1, 13))
  })

  it('never puts an older page in the place of what was pushed while it was on its way', async () => {
    host([[1, 1, 3, null]])
    const journal = openJournal('s')
    await journal.load()
    const catching = journal.refresh()
    journal.put({ type: 'reply', id: 't1:3', cursor: 3, at: 1, turn: 't1', commission: 'c1', text: '3 and more' })
    await catching
    expect(holdOf(journal, 't1').entries.value[2]).toMatchObject({ text: '3 and more' })
  })

  /** The host's next answers, given in the order the test says: each is what it had when it was asked. */
  function holdBack() {
    const waiting: (() => void)[] = []
    const answer = vi.mocked(getJournal).getMockImplementation()!
    vi.mocked(getJournal).mockImplementation(async (...asked) => {
      const page = await answer(...asked)
      await new Promise<void>((done) => { waiting.push(done) })
      return page
    })
    return waiting
  }

  it('does not go back to an older answer that comes after a newer one', async () => {
    host([[1, 1, 3, null]])
    const journal = openJournal('s')
    await journal.load()
    let waiting = holdBack()
    const older = journal.refresh()
    await vi.advanceTimersByTimeAsync(0)
    host([[1, 1, 3]])
    const later = waiting
    waiting = holdBack()
    const newer = journal.refresh()
    await vi.advanceTimersByTimeAsync(0)
    waiting[0]!()
    await newer
    later[0]!()
    await older
    expect(holdOf(journal, 't1').view.value.end).toBe('done')
    expect(rowsOf(journal, 't1')).toEqual(range(1, 3))
    expect(holdOf(journal, 't1').loaded.value).toBe(true)
  })

  it('keeps what was written after the page was made, and says nothing twice', async () => {
    const reply = (text: string): JournalEntry => ({ type: 'reply', id: 'r', cursor: 2, at: 1, turn: 't1', commission: 'c1', text })
    const ran = (result: string) => ({ type: 'tool', id: 'x', cursor: 3, at: 1, turn: 't1', commission: 'c1', call_id: 'x', tool: 'bash', tool_kind: 'shell', state: 'running', ended_at: null, subject: 'x', args: '', args_full: null, result, result_full: null }) as unknown as JournalEntry
    const say = (entry: string, type: DeltaEvent['type'], text: string): DeltaEvent => ({ session: 's', entry, type, turn: 't1', commission: 'c1', text })
    const answer = (...entries: JournalEntry[]) => vi.mocked(getJournal).mockResolvedValue({ entries, before: null })
    vi.mocked(getOutline).mockResolvedValue({ turns: [{ ...outline(1, 1, 3), ended_at: null, end: null }] })
    answer(reply('a'), ran('1\n2\n'))
    const journal = openJournal('s')
    await journal.load()
    const written = () => holdOf(journal, 't1').view.value.pieces.map((piece) => (piece.kind === 'reply' ? piece.text : piece.kind === 'process' ? (piece.steps[0] as ToolEntry).result : ''))
    journal.add(say('r', 'reply', 'b'))
    await vi.advanceTimersByTimeAsync(60)
    journal.add(say('r', 'reply', 'c'))
    journal.add(say('x', 'tool', '3\n4\n'))
    // Made between the two pieces; of the output it has the last lines only.
    answer(reply('ab'), ran('2\n3\n'))
    await journal.refresh()
    await vi.advanceTimersByTimeAsync(60)
    expect(written()).toEqual(['abc', '2\n3\n4\n'])
    // Made after all of it: nothing is left over.
    answer(reply('abcd'), ran('3\n4\n5\n'))
    await journal.refresh()
    expect(written()).toEqual(['abcd', '3\n4\n5\n'])
    // Pushed, an entry has everything that was pushed before it.
    journal.add(say('r', 'reply', 'e'))
    journal.put(reply('abcd, e'))
    await vi.advanceTimersByTimeAsync(60)
    expect(written()[0]).toBe('abcd, e')
  })

  it('knows how far it holds what the list says: what was listed before it was asked, and what is pushed with nothing missing', async () => {
    host([[1, 1, 3, null]])
    const now = { listed: 3 }
    const journal = openJournal('s', { listed: () => now.listed })
    journal.reach(3)
    expect(journal.reached.value).toBe(0)
    await journal.load()
    expect(journal.reached.value).toBe(3)
    // The list came while the journal was on its way: it may know more than was read.
    const asking = journal.refresh()
    now.listed = 7
    await asking
    expect(journal.reached.value).toBe(3)
    await journal.refresh()
    expect(journal.reached.value).toBe(7)
    const catching = journal.refresh()
    journal.reach(9)
    expect(journal.reached.value).toBe(7)
    await catching
    expect(journal.reached.value).toBe(9)
    journal.reach(12)
    expect(journal.reached.value).toBe(12)
  })

  it('reads what stands between two turns with the one before it, and what stands before the first', async () => {
    const line = (cursor: number): JournalEntry => ({ type: 'compacted', id: `x${cursor}`, cursor, at: 1, turn: null, commission: null, tokens_before: 9, summary: 's' })
    // The second one fills its pages exactly: nothing before it comes along by chance.
    host([[1, 5, 8], [2, 10, 15], [3, 16, 18]])
    const answer = vi.mocked(getJournal).getMockImplementation()!
    const lines = [line(1), line(9)]
    vi.mocked(getJournal).mockImplementation(async (session, before = Infinity) => {
      const page = await answer(session, before)
      const from = page.before ?? 0
      const more = lines.filter((entry) => entry.cursor < before && entry.cursor >= from)
      return { entries: [...page.entries, ...more].sort((a, b) => a.cursor - b.cursor), before: page.before }
    })
    const journal = openJournal('s')
    await journal.load()
    expect(journal.turns.value.map((turn) => turn.id)).toEqual(['t1', 't2', 't3'])
    for (const turn of ['t2', 't1']) await journal.ensure(turn)
    expect(journal.turns.value.map((turn) => turn.id)).toEqual(['between:x1', 't1', 'between:x9', 't2', 't3'])
    // Once is enough: nothing of it is asked for again.
    vi.mocked(getJournal).mockClear()
    for (const turn of ['t1', 't2', 't3']) await journal.ensure(turn)
    expect(getJournal).not.toHaveBeenCalled()
  })

  it('sees that the page at the end is older than the table of contents, and reads the rest', async () => {
    host([[1, 1, 3, null]])
    vi.mocked(getOutline).mockResolvedValue({ turns: [{ ...outline(1, 1, 4), ended_at: null, end: null }] })
    const journal = openJournal('s')
    await journal.load()
    expect(holdOf(journal, 't1').loaded.value).toBe(false)
    host([[1, 1, 4, null]])
    await journal.ensure('t1')
    expect(rowsOf(journal, 't1')).toEqual(range(1, 4))
    expect(holdOf(journal, 't1').loaded.value).toBe(true)
  })

  it('ends where the host has no more to give, and does not ask forever', async () => {
    vi.mocked(getOutline).mockResolvedValue({ turns: [outline(1, 5, 90)] })
    vi.mocked(getJournal).mockResolvedValue({ entries: [], before: 40 })
    const journal = openJournal('s')
    await journal.load()
    vi.mocked(getJournal).mockClear()
    await journal.ensure('t1')
    expect(vi.mocked(getJournal).mock.calls.length).toBeLessThan(4)
    expect(holdOf(journal, 't1').loaded.value).toBe(true)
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
