/**
 * The journal: how entries become turns, how what is pushed is put in place, how older turns are read.
 * The fixtures are what the host is to answer (docs/design/nekopower-agency/03-session-journal-and-stream.md).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import builtin from '../fixtures/journal-builtin.json'
import dsh from '../fixtures/journal-dsh.json'
import stream from '../fixtures/stream.json'
import { changesOf, onlyChanged } from './changes'
import { getChanges, getJournal, getOutline } from './client'
import { languageOf, piecesOf } from './highlight'
import { isBetween, openJournal } from './journal'
import { countSteps, namedKinds, spanOf, turnView } from './turns'
import type { DeltaEvent, EntryEvent, JournalChanges, JournalEntry, JournalPage, ToolEntry, TurnOutline } from './types'

vi.mock('./client', () => ({ getChanges: vi.fn(), getJournal: vi.fn(), getOutline: vi.fn() }))
const entriesOf = (file: { entries: unknown[] }) => structuredClone(file.entries) as JournalEntry[]
const turnOf = (entries: JournalEntry[], commission: string) => {
  const head = entries.find((entry) => entry.type === 'turn' && entry.commission === commission)!
  return { id: head.id, mine: entries.filter((entry) => entry.turn === head.id) }
}
const view = (entries: JournalEntry[], commission: string) => {
  const { id, mine } = turnOf(entries, commission)
  return turnView(id, mine, [], null, true)
}

it('what is carried along from an earlier commission stands where the host puts it, also on a page that looks on', () => {
  const journal = openJournal('s')
  const brief = (id: string, cursor: number, rev: number, turn: string | null = null) => ({ type: 'brief', id, cursor, rev, at: 1, turn, commission: 'c', from: 'user', human: true, text: id }) as JournalEntry
  const shown = () => journal.turns.value.flatMap((turn) => turn.entries.value.filter((entry) => entry.type === 'brief').map((entry) => entry.id))
  journal.put(brief('new', 10, 12))
  journal.put(brief('meanwhile', 11, 11))
  expect(shown()).toEqual(['new', 'meanwhile'])
  // Said before both, and put down after them: they change places.
  for (const entry of [brief('earlier', 10, 12), brief('new', 11, 13), brief('meanwhile', 12, 13)]) journal.put(entry)
  expect(shown()).toEqual(['earlier', 'new', 'meanwhile'])
  journal.put({ type: 'turn', id: 't', cursor: 10, rev: 14, at: 1, turn: 't', commission: 'c', ended_at: null, end: null, usage: { requests: 0, tokens: 0 } } as unknown as JournalEntry)
  for (const entry of [brief('earlier', 10, 14, 't'), brief('new', 10, 14, 't'), brief('meanwhile', 11, 14, 't')]) journal.put(entry)
  expect(shown()).toEqual(['earlier', 'new', 'meanwhile'])
  journal.close()
})

describe('a turn', () => {
  it('gathers what lies between two replies into one process, and keeps the replies out of it', () => {
    const turn = view(entriesOf(dsh), 'c-1')
    expect(turn.briefs.map((brief) => brief.from)).toEqual(['character'])
    expect(turn.pieces.map((piece) => piece.kind)).toEqual(['process', 'reply'])
    expect(turn.end).toBe('done')
  })

  it('says that it tries again by itself for as long as nothing of its own comes after, and lists that nowhere', () => {
    let cursor = 0
    const put = (type: string, more = {}) => ({ type, id: `x:${++cursor}`, cursor, rev: cursor, at: cursor, turn: 't', commission: 'x', ...more }) as unknown as JournalEntry
    const [head, told, tries] = [{ ...put('turn', { ended_at: null, end: null }), id: 't' } as JournalEntry, put('brief', { from: 'user', human: true, text: '收拾' }), put('retrying')]
    const shown = (entries: JournalEntry[], drafts: Parameters<typeof turnView>[2] = []) => turnView('t', entries, drafts, null, true)
    expect(shown([head, told, tries])).toMatchObject({ retrying: true, pieces: [], briefs: [{ text: '收拾' }] })
    // What the user adds meanwhile is nothing it did; a notice, the house's or its own, does not say that it got through.
    const meanwhile = [head, told, tries, put('brief', { from: 'user', human: true, text: '先做客厅' }), put('notice', { code: 'child_result', level: 'info' }), put('notice', { code: 'agent_notice', level: 'info', detail: 'Trying another way' })]
    expect(shown(meanwhile).retrying).toBe(true)
    // Nor is that a call from before gives something, or ends: that needs no service.
    const ran = (more = {}) => ({ ...put('tool', { call_id: 'a', state: 'running', ended_at: null, tool_kind: 'shell', subject: 'x', result: '', result_size: 0, ...more }), id: 'x:ran', cursor: tries.cursor - .5 }) as JournalEntry
    expect(shown([head, told, ran(), tries], [{ id: 'x:ran', type: 'tool', text: '3 箱', from: 0, at: 9 }]).retrying).toBe(true)
    expect(shown([head, told, ran({ state: 'ok', ended_at: 9 }), tries]).retrying).toBe(true)
    // It got through: the first piece of what it says, before that is an entry; or a step.
    expect(shown(meanwhile, [{ id: 'next', type: 'reply', text: '好', from: 0, at: 9 }]).retrying).toBe(false)
    const reply = put('reply', { text: '好' })
    expect(shown([...meanwhile, reply])).toMatchObject({ retrying: false })
    expect(shown([...meanwhile, put('tool', { state: 'running', ended_at: null, tool_kind: 'read', subject: 'a.md', result: '' })]).retrying).toBe(false)
    // Cut off again; what came before is there still. Over, it tries no more.
    const again = put('retrying')
    expect(shown([...meanwhile, reply, again])).toMatchObject({ retrying: true, pieces: [{ kind: 'line' }, { kind: 'line' }, { kind: 'reply', text: '好' }] })
    expect(shown([{ ...head, end: 'failed', ended_at: 99 } as JournalEntry, told, tries]).retrying).toBe(false)
  })

  it('splits the process where the user put in a word, and lists each kind of entry somewhere', () => {
    const turn = view(entriesOf(builtin), 'c-5')
    // (It answered, and reported that in other words.)
    expect(turn.pieces.map((piece) => piece.kind)).toEqual(['process', 'brief', 'who', 'process', 'reply', 'reply'])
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
    expect(turnView(id, twice, [], null, true).pieces.map((piece) => piece.kind)).toEqual(['process', 'brief', 'brief', 'who', 'process', 'reply', 'reply'])
    // Not heard yet: nobody goes on.
    expect(turnView(id, mine.slice(0, at + 1), [], null, true).pieces.map((piece) => piece.kind)).toEqual(['process', 'brief'])
    const writing = turnView(id, mine.slice(0, at + 1), [{ id: 'next', type: 'reply', text: '有雨', from: 0, at: 9 }], null, true).pieces.slice(2)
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

  it('says that something is left out between the beginning of a long thought and what is thought now', () => {
    const thought = { type: 'thinking', id: 'y', cursor: 2, rev: 2, at: 1, turn: 't1', commission: 'c1', text: 'At first', ended_at: null }
    const said = (full: unknown, from: number) => turnView('t1', [{ ...thought, full } as unknown as JournalEntry], [{ id: 'y', type: 'thinking', text: ' at last', from, at: 2 }], null, true).pieces
    expect(said({ commission: 'c1', seq: 2, field: 'text', size: 900 }, 900)).toMatchObject([{ steps: [{ text: 'At first\n…\n at last' }] }])
    expect(said(null, 8)).toMatchObject([{ steps: [{ text: 'At first at last' }] }])
  })
  it('says a report where nothing else was said', () => {
    const { id, mine } = turnOf(entriesOf(builtin), 'c-5')
    const quiet = mine.filter((entry) => entry.type !== 'reply')
    const last = turnView(id, quiet, [], null, true).pieces.pop()!
    expect(last.kind === 'reply' && last.text).toContain('没有雨')
  })
  it('says a report whatever it said before that, once the turn is over; and not where it said it itself', () => {
    let cursor = 0
    const put = (type: string, more = {}) => ({ type, id: `x:${++cursor}`, cursor, rev: cursor, at: cursor, turn: 't', commission: 'x', ...more }) as unknown as JournalEntry
    const [begins, looks, through, answers] = [put('reply', { text: '我来看一下这三个文件。' }), put('tool', { state: 'ok', ended_at: 2, tool_kind: 'read', subject: 'prices.csv', result: '' }), put('reply', { text: '我看完了。' }), put('reply', { text: '最贵的是丝绸。' })]
    const report = (text: string, status = 'done') => put('report', { status, text, artifacts: [] })
    const ready = report('最贵的是丝绸（48）')
    const said = (entries: JournalEntry[], end: string | null = 'done', drafts: Parameters<typeof turnView>[2] = []) =>
      turnView('t', [{ ...put('turn', { ended_at: end && 9, end }), id: 't' } as JournalEntry, ...entries], drafts, null, true)
        .pieces.flatMap((piece) => (piece.kind === 'reply' ? [piece.text] : []))
    expect(said([begins, looks, ready])).toEqual(['我来看一下这三个文件。', '最贵的是丝绸（48）'])
    // Right before it reports, too, and also where that is an answer already, in other words.
    expect(said([looks, through, ready])).toEqual(['我看完了。', '最贵的是丝绸（48）'])
    expect(said([looks, answers, ready])).toEqual(['最贵的是丝绸。', '最贵的是丝绸（48）'])
    // The same word for word is there once.
    expect(said([looks, put('reply', { text: '\n最贵的是丝绸（48） ' }), ready])).toHaveLength(1)
    // As the agents of other makers do: once more after it reported. Not twice, whatever it did then.
    expect(said([begins, looks, ready, answers])).toEqual(['我来看一下这三个文件。', '最贵的是丝绸。'])
    expect(said([looks, ready, answers, put('plan', { steps: [] })])).toEqual(['最贵的是丝绸。'])
    // What it reported last, where there are two; how far it got, said along the way, is a step.
    expect(said([looks, ready, answers, looks, report('还差一个文件', 'blocked')])).toEqual(['最贵的是丝绸。', '还差一个文件'])
    expect(said([begins, report('看完两个了', 'progress')])).toEqual(['我来看一下这三个文件。'])
    // It is still at it: it may say it itself yet, and what is written of that meanwhile is that.
    expect(said([begins, looks, ready], null)).toEqual(['我来看一下这三个文件。'])
    expect(said([begins, looks, ready], null, [{ id: 'next', type: 'reply', text: '最贵', from: 0, at: 9 }])).toEqual(['我来看一下这三个文件。', '最贵'])
    // So it is where what it was for is over already, and only its run goes on: by its row, or by the table of contents where that is all there is.
    const over = { ...put('turn', { ended_at: 9, end: 'done', running: true }), id: 't' } as JournalEntry
    const kinds = (view: ReturnType<typeof turnView>) => view.pieces.map((piece) => piece.kind)
    expect(kinds(turnView('t', [over, looks, ready], [], null, true))).toEqual(['process'])
    const outline = { turn: 't', end: 'done', running: true, kinds: {} } as unknown as TurnOutline
    expect(kinds(turnView('t', [looks, ready], [], outline, false))).toEqual(['process'])
    expect(kinds(turnView('t', [looks, ready], [], { ...outline, running: undefined }, false))).toEqual(['process', 'reply'])
  })
  it('has a report stand where it was made, where the user spoke after it', () => {
    let cursor = 0
    const put = (type: string, more = {}) => ({ type, id: `x:${++cursor}`, cursor, rev: cursor, at: cursor, turn: 't', commission: 'x', ...more }) as unknown as JournalEntry
    const word = (text: string) => put('brief', { from: 'user', human: true, text })
    const step = () => put('tool', { state: 'ok', ended_at: 2, tool_kind: 'read', subject: 'a.csv', result: '' })
    const kinds = (...entries: JournalEntry[]) => turnView('t', [{ ...put('turn', { ended_at: 9, end: 'stopped' }), id: 't' } as JournalEntry, ...entries], [], null, true).pieces.map((piece) => piece.kind)
    const ready = () => put('report', { status: 'done', text: '好了', artifacts: [] })
    expect(kinds(step(), ready(), word('再看看茶'), step())).toEqual(['process', 'reply', 'brief', 'who', 'process'])
    // Named anew where somebody had spoken before it as well.
    expect(kinds(step(), word('快点'), ready(), word('再看看茶'), step())).toEqual(['process', 'brief', 'who', 'reply', 'brief', 'who', 'process'])
    expect(kinds(step(), word('快点'), ready())).toEqual(['process', 'brief', 'who', 'reply'])
    // What it reports to that word stands after it.
    expect(kinds(step(), ready(), word('再看看茶'), ready())).toEqual(['process', 'brief', 'who', 'reply'])
  })
})

describe('the line of a process', () => {
  const steps = (...kinds: [ToolEntry['tool_kind'], string][]) => kinds.map(([tool_kind, subject], at) => ({ type: 'tool', id: `${at}`, tool_kind, subject, at, ended_at: at + 1 }) as ToolEntry)
  it('counts a file once however often it was read, and every command', () => {
    expect(countSteps(steps(['read', 'a'], ['read', 'a'], ['read', 'b'], ['shell', 'x'], ['shell', 'x']))).toEqual([{ kind: 'read', count: 2 }, { kind: 'shell', count: 2 }])
  })
  it('counts no file as changed that could not be; one that was in the end is', () => {
    const [once, again, read] = steps(['edit', 'a'], ['edit', 'a'], ['read', 'a'])
    const state = (entry: ToolEntry | undefined, at: ToolEntry['state']) => ({ ...entry, state: at }) as ToolEntry
    expect(countSteps([state(once, 'failed'), state(read, 'failed')])).toEqual([{ kind: 'read', count: 1 }])
    expect(countSteps([state(once, 'denied'), state(again, 'ok')])).toEqual([{ kind: 'edit', count: 1 }])
  })
  it('counts all of a team that was sent out in one call', () => {
    const [one, team] = steps(['agent', 'a'], ['agent', 'b'])
    const child = { session_id: 's', name: 'n', preset: 'general', avatar: 'general', runtime: 'builtin', state: 'done' as const }
    expect(countSteps([{ ...one, child } as ToolEntry, { ...team, child, children: [child, child, child] } as ToolEntry])).toEqual([{ kind: 'agent', count: 4 }])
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
    turn: `t${at}`, commission: `c${at}`, first, last, rev: last, at, ended_at: at + 1, end: 'done', from: 'user', human: true, brief: `brief ${at}`, steps: 1, kinds: { read: 1 }, failed: 0, has_reply: true, files_changed: 0,
  })
  const turnEntries = (at: number): JournalEntry[] => {
    const base = { turn: `t${at}`, commission: `c${at}`, at }
    return [
      { ...base, type: 'turn', id: `t${at}`, cursor: at * 10, rev: at * 10, ended_at: at + 1, end: 'done' },
      { ...base, type: 'brief', id: `b${at}`, cursor: at * 10 + 1, rev: at * 10 + 1, from: 'user', human: true, text: `brief ${at}` },
      { ...base, type: 'reply', id: `r${at}`, cursor: at * 10 + 2, rev: at * 10 + 2, text: `reply ${at}` },
    ]
  }
  const all = [1, 2, 3, 4].flatMap(turnEntries)
  beforeEach(() => {
    vi.useFakeTimers()
    vi.mocked(getOutline).mockResolvedValue({ turns: [1, 2, 3, 4].map((at) => outline(at, at * 10, at * 10 + 2)), between: [], cursor: 0 })
    vi.mocked(getJournal).mockImplementation(async (_session, before = Infinity) => {
      const older = all.filter((entry) => entry.cursor < before)
      const entries = older.slice(-4)
      return { entries: structuredClone(entries), before: older.length > entries.length ? entries[0]!.cursor : null }
    })
    // Of all the pages there are, what is newer than the row that is asked about.
    vi.mocked(getChanges).mockImplementation(async (session, since) => {
      const entries: JournalEntry[] = []
      for (let before: number | null | undefined; before !== null;) {
        const page: JournalPage = await getJournal(session, before)
        entries.push(...page.entries)
        before = page.before !== null && page.before < (before ?? Infinity) ? page.before : null
      }
      return { entries: entries.filter((entry) => entry.rev > since).sort((a, b) => a.rev - b.rev), next: null }
    })
  })
  afterEach(() => { vi.useRealTimers(); vi.clearAllMocks() })

  it('says what was reported once its run is over, or its host went away and nothing more comes of it', async () => {
    const base = { turn: 't4', commission: 'c4', at: 4 }
    const going = [
      { ...turnEntries(4)[0]!, rev: 44, running: true }, turnEntries(4)[1]!,
      { ...base, type: 'report', id: 'said', cursor: 43, rev: 43, status: 'done', text: '好了', artifacts: [] },
    ] as JournalEntry[]
    const contents = (running: boolean) => ({ turns: [{ ...outline(4, 40, 43), rev: 44, ...(running ? { running } : {}) }], between: [], cursor: 44 })
    const open = async () => {
      vi.mocked(getOutline).mockResolvedValue(contents(true))
      vi.mocked(getJournal).mockResolvedValue({ entries: structuredClone(going), before: null })
      vi.mocked(getChanges).mockResolvedValue({ entries: [], next: null })
      const journal = openJournal('s')
      await journal.load()
      return { journal, said: () => journal.turns.value[0]!.view.value.pieces.map((piece) => piece.kind) }
    }
    const one = await open()
    expect(one.said()).toEqual([])
    // Its run ends: its row is newer than the table of contents, which still has it at work.
    one.journal.put({ ...going[0]!, rev: 45, running: undefined } as JournalEntry)
    expect(one.said()).toEqual(['reply'])
    // The host was started anew meanwhile: nothing newer is on record, and the table of contents, read once more, has it at work no more.
    const other = await open()
    vi.mocked(getOutline).mockResolvedValue(contents(false))
    await other.journal.load()
    expect(other.said()).toEqual(['reply'])
    // Read before that and here after it, one that has it at work changes nothing.
    vi.mocked(getOutline).mockResolvedValue(contents(true))
    await other.journal.load()
    expect(other.said()).toEqual(['reply'])
  })
  it('has every turn at once, the older ones as their line in the table of contents', async () => {
    const journal = openJournal('s')
    await journal.load()
    expect(journal.turns.value.map((turn) => [turn.id, turn.loaded.value])).toEqual([['t1', false], ['t2', false], ['t3', false], ['t4', true]])
    const skeleton = journal.turns.value[0]!.view.value
    expect(skeleton.briefs[0]!.text).toBe('brief 1')
    expect(skeleton.loaded).toBe(false)
  })

  it('takes in nothing of a later writing, and says so once, whatever was asked for', async () => {
    for (const ask of ['load', 'ensure'] as const) {
      const anew = vi.fn()
      const journal = openJournal('s', undefined, anew)
      await journal.load()
      const before = journal.turns.value.map((turn) => turn.entries.value.length)
      const [outline, page, changes] = [getOutline, getJournal, getChanges].map((each) => vi.mocked(each).getMockImplementation()!)
      for (const [each, real] of [[getOutline, outline], [getJournal, page], [getChanges, changes]] as const) {
        vi.mocked(each as typeof getJournal).mockImplementation(async (...given) => ({ ...(await (real as typeof getJournal)(...given)), epoch: 1 }))
      }
      await (ask === 'load' ? journal.load() : journal.ensure('t1'))
      await journal.load()
      expect(anew).toHaveBeenCalledTimes(1)
      expect(journal.turns.value.map((turn) => turn.entries.value.length)).toEqual(before)
      vi.mocked(getOutline).mockImplementation(outline as typeof getOutline)
      vi.mocked(getJournal).mockImplementation(page as typeof getJournal)
      vi.mocked(getChanges).mockImplementation(changes as typeof getChanges)
    }
  })

  it('knows when it heard the last of a reply: the words as they come, or the reply as it is put down where they were missed', async () => {
    const journal = openJournal('s')
    const reply = { ...all.find((entry) => entry.id === 'r4')!, id: 'r5', turn: 't5', commission: 'c5', cursor: 90, rev: 90, text: '先' } as JournalEntry
    const heard = () => journal.turns.value.find((turn) => turn.id === reply.turn)?.lastWord.value
    // What is read from before was not heard just now.
    await journal.load()
    expect(journal.turns.value.map((turn) => turn.lastWord.value)).toEqual([0, 0, 0, 0])
    journal.put(reply)
    vi.advanceTimersByTime(100_000)
    const later = Date.now() / 1000
    journal.put({ ...reply, rev: 91, text: '先看厨房' } as JournalEntry)
    expect(heard()).toBe(later)
    vi.advanceTimersByTime(100_000)
    journal.add({ session: 's', entry: 'r5', type: 'reply', turn: 't5', commission: 'c5', offset: 4, text: '的箱子' })
    vi.advanceTimersByTime(1000)
    expect(heard()).toBeGreaterThan(later + 99)
    // What a step puts out is told by the step.
    const last = heard()
    vi.advanceTimersByTime(100_000)
    journal.add({ session: 's', entry: 'x', type: 'tool', turn: 't5', commission: 'c5', offset: 0, text: '3 箱' })
    vi.advanceTimersByTime(1000)
    expect(heard()).toBe(last)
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

  /** Turns of any length: `spans` says from which row to which each goes; three rows a page. How one ended is a row of its own. */
  function host(spans: [turn: number, first: number, last: number, end?: 'done' | null][]) {
    const entries = spans.flatMap(([at, first, last, end = 'done']) => Array.from({ length: last - first + 1 }, (_, index): JournalEntry => {
      const base = { turn: `t${at}`, commission: `c${at}`, at, cursor: first + index, rev: index || !end ? first + index : last + 1 }
      return index ? { ...base, type: 'reply', id: `t${at}:${first + index}`, text: `${first + index}` } : { ...base, type: 'turn', id: `t${at}`, ended_at: end ? at : null, end }
    }))
    vi.mocked(getOutline).mockImplementation(async () => ({ turns: spans.map(([at, first, last, end = 'done']) => ({ ...outline(at, first, last), rev: end ? last + 1 : last, ended_at: end ? at : null, end })), between: [], cursor: 0 }))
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
    journal.put({ type: 'reply', id: 't1:10', cursor: 10, rev: 10, at: 1, turn: 't1', commission: 'c1', text: '10' })
    await loading
    expect(holdOf(journal, 't1').loaded.value).toBe(false)
    expect(holdOf(journal, 't1').view.value.loaded).toBe(false)
    await journal.ensure('t1')
    expect(rowsOf(journal, 't1')).toEqual(range(1, 10))
  })

  it('has what happened while nothing was heard, also where it lies before the page at the end', async () => {
    host([[1, 1, 3, null]])
    const journal = openJournal('s')
    await journal.load()
    expect(holdOf(journal, 't1').loaded.value).toBe(true)
    host([[1, 1, 5], [2, 6, 14]])
    await journal.load()
    const first = holdOf(journal, 't1')
    expect(first.loaded.value).toBe(true)
    expect(rowsOf(journal, 't1')).toEqual(range(1, 5))
    expect(first.view.value.end).toBe('done')
    expect(rowsOf(journal, 't2')).toEqual(range(6, 14))
    expect(holdOf(journal, 't2').loaded.value).toBe(true)
  })

  it('goes on from what it has: a long turn at work is not read over and over', async () => {
    host([[1, 1, 9, null]])
    const journal = openJournal('s')
    await journal.load()
    await journal.ensure('t1')
    host([[1, 1, 11, null]])
    await journal.load()
    expect(holdOf(journal, 't1').loaded.value).toBe(true)
    // Its first entry says how it ended, and stands far up.
    host([[1, 1, 12]])
    await journal.load()
    expect(holdOf(journal, 't1').loaded.value).toBe(true)
    expect(holdOf(journal, 't1').view.value.end).toBe('done')
    // Each time from where the last answer ended.
    expect(vi.mocked(getChanges).mock.calls.map(([, since]) => since)).toEqual([9, 11])
  })

  it('does not count what is pushed as read: what was missed before it is asked for all the same', async () => {
    host([[1, 1, 3, null]])
    const journal = openJournal('s')
    await journal.load()
    host([[1, 1, 12, null]])
    const catching = journal.load()
    journal.put({ type: 'reply', id: 't1:13', cursor: 13, rev: 13, at: 1, turn: 't1', commission: 'c1', text: '13' })
    await catching
    expect(getChanges).toHaveBeenLastCalledWith('s', 3)
    expect(rowsOf(journal, 't1')).toEqual(range(1, 13))
  })

  it('never puts an older page in the place of what was pushed while it was on its way', async () => {
    host([[1, 1, 3, null]])
    const journal = openJournal('s')
    await journal.load()
    const catching = journal.load()
    journal.put({ type: 'reply', id: 't1:3', cursor: 3, rev: 9, at: 1, turn: 't1', commission: 'c1', text: '3 and more' })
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
    const older = journal.load()
    await vi.advanceTimersByTimeAsync(0)
    host([[1, 1, 3]])
    const later = waiting
    waiting = holdBack()
    const newer = journal.load()
    await vi.advanceTimersByTimeAsync(0)
    waiting[0]!()
    await newer
    later[0]!()
    await older
    expect(holdOf(journal, 't1').view.value.end).toBe('done')
    expect(rowsOf(journal, 't1')).toEqual(range(1, 3))
    expect(holdOf(journal, 't1').loaded.value).toBe(true)
  })

  it('does not go back to an older table of contents', async () => {
    const told = (rev: number, more: Partial<TurnOutline>) => ({ turns: [{ ...outline(1, 1, 9), rev, ...more }, outline(2, 11, 13)], between: [], cursor: 0 })
    vi.mocked(getJournal).mockResolvedValue({ entries: [], before: 11 })
    const answers: ((value: ReturnType<typeof told>) => void)[] = []
    vi.mocked(getOutline).mockResolvedValueOnce(told(4, { steps: 1, end: null })).mockImplementation(() => new Promise((done) => { answers.push(done) }))
    const journal = openJournal('s')
    await journal.load()
    const older = journal.load()
    const newer = journal.load()
    await vi.advanceTimersByTimeAsync(0)
    answers[1]!(told(10, { steps: 7 }))
    await newer
    answers[0]!(told(8, { steps: 5, end: null }))
    await older
    expect(holdOf(journal, 't1').outline.value).toMatchObject({ rev: 10, steps: 7, end: 'done' })
  })

  it('has what changed in the midst of a turn, though it is no longer than before', async () => {
    host([[1, 1, 9], [2, 11, 13]])
    const journal = openJournal('s')
    await journal.load()
    await journal.ensure('t1')
    const answer = vi.mocked(getJournal).getMockImplementation()!
    vi.mocked(getJournal).mockImplementation(async (session, before) => {
      const page = await answer(session, before)
      return { ...page, entries: page.entries.map((entry) => (entry.cursor === 5 ? { ...entry, rev: 20, text: 'landed' } as JournalEntry : entry)) }
    })
    vi.mocked(getOutline).mockResolvedValue({ turns: [{ ...outline(1, 1, 9), rev: 20 }, { ...outline(2, 11, 13), rev: 14 }], between: [], cursor: 0 })
    await journal.load()
    expect(holdOf(journal, 't1').entries.value[4]).toMatchObject({ text: 'landed' })
    expect(holdOf(journal, 't1').loaded.value).toBe(true)
  })

  it('puts a piece of a text where it belongs, whatever came before it: nothing twice, nothing lost', async () => {
    const reply = (text: string, rev: number): JournalEntry => ({ type: 'reply', id: 'r', cursor: 2, rev, at: 1, turn: 't1', commission: 'c1', text })
    const ran = (result: string, rev: number, size: number | null = null) => ({
      type: 'tool', id: 'x', cursor: 3, rev, at: 1, turn: 't1', commission: 'c1', call_id: 'x', tool: 'bash', tool_kind: 'shell', state: 'running', ended_at: null, subject: 'x',
      args: '', args_full: null, result, result_full: size === null ? null : { commission: 'c1', seq: 3, field: 'result', size },
    }) as unknown as JournalEntry
    const say = (entry: string, type: DeltaEvent['type'], offset: number, text: string): DeltaEvent => ({ session: 's', entry, type, turn: 't1', commission: 'c1', offset, text })
    const answer = (...entries: JournalEntry[]) => vi.mocked(getJournal).mockResolvedValue({ entries, before: null })
    vi.mocked(getOutline).mockResolvedValue({ turns: [{ ...outline(1, 1, 3), ended_at: null, end: null }], between: [], cursor: 0 })
    answer(reply('a', 2), ran('1\n2\n', 3))
    const journal = openJournal('s')
    await journal.load()
    const written = () => holdOf(journal, 't1').view.value.pieces.map((piece) => (piece.kind === 'reply' ? piece.text : piece.kind === 'process' ? (piece.steps[0] as ToolEntry).result : ''))
    journal.add(say('r', 'reply', 1, 'b'))
    await vi.advanceTimersByTimeAsync(60)
    journal.add(say('r', 'reply', 2, 'c'))
    journal.add(say('x', 'tool', 4, '3\n4\n'))
    // Made between the two pieces; of the output it has the last lines only.
    answer(reply('ab', 4), ran('2\n3\n', 5, 6))
    await journal.load()
    await vi.advanceTimersByTimeAsync(60)
    expect(written()).toEqual(['abc', '2\n3\n4\n'])
    // Made after all of it: nothing is left over. Said again, it is there already.
    answer(reply('abcd', 6), ran('3\n4\n5\n', 7, 10))
    await journal.load()
    journal.add(say('r', 'reply', 2, 'cd'))
    await vi.advanceTimersByTimeAsync(60)
    expect(written()).toEqual(['abcd', '3\n4\n5\n'])
    // A piece and the entry it is a part of within one drawing.
    journal.add(say('r', 'reply', 4, 'e'))
    journal.put(reply('abcde', 8))
    journal.add(say('r', 'reply', 5, 'f'))
    await vi.advanceTimersByTimeAsync(60)
    expect(written()[0]).toBe('abcdef')
  })

  it('has the output of a call with no whole to read as far as its entry says it came: nothing twice, nothing lost', async () => {
    // Its entry has the last lines of the output only, and no whole: how far the output came is said beside them.
    const ran = (result: string, rev: number, size: number) => ({
      type: 'tool', id: 'x', cursor: 3, rev, at: 1, turn: 't1', commission: 'c1', call_id: 'x', tool: 'bash', tool_kind: 'shell', state: 'running', ended_at: null, subject: 'x',
      args: '', args_full: null, result, result_full: null, result_size: size,
    }) as unknown as JournalEntry
    const say = (offset: number, text: string): DeltaEvent => ({ session: 's', entry: 'x', type: 'tool', turn: 't1', commission: 'c1', offset, text })
    const answer = (...entries: JournalEntry[]) => vi.mocked(getJournal).mockResolvedValue({ entries, before: null })
    vi.mocked(getOutline).mockResolvedValue({ turns: [{ ...outline(1, 1, 3), ended_at: null, end: null }], between: [], cursor: 0 })
    answer(ran('1\n2\n', 3, 4))
    const journal = openJournal('s')
    await journal.load()
    const written = () => holdOf(journal, 't1').view.value.pieces.flatMap((piece) => (piece.kind === 'process' ? [(piece.steps[0] as ToolEntry).result] : []))
    journal.add(say(4, '3\n4\n'))
    await vi.advanceTimersByTimeAsync(60)
    expect(written()).toEqual(['1\n2\n3\n4\n'])
    // Made after that piece, with no more than the end of the output.
    answer(ran('3\n4\n', 5, 8))
    await journal.load()
    await vi.advanceTimersByTimeAsync(60)
    expect(written()).toEqual(['3\n4\n'])
    // Said again, it is there already; what comes after it goes on from where the output came to.
    journal.add(say(6, '4\n'))
    journal.add(say(8, '5\n'))
    await vi.advanceTimersByTimeAsync(60)
    expect(written()).toEqual(['3\n4\n5\n'])
  })

  it('has a step that is over as its entry says, however much was written on the way', async () => {
    host([[1, 1, 2, null]])
    const journal = openJournal('s')
    await journal.load()
    const say = (entry: string, type: DeltaEvent['type'], offset: number, text: string) => journal.add({ session: 's', entry, type, turn: 't1', commission: 'c1', offset, text })
    const step = { cursor: 5, rev: 9, at: 1, turn: 't1', commission: 'c1', ended_at: 2 }
    say('x', 'tool', 0, 'a hundred lines on the way')
    say('y', 'thinking', 0, 'this, or that, or rather')
    await vi.advanceTimersByTimeAsync(60)
    journal.put({ ...step, type: 'tool', id: 'x', call_id: 'x', tool: 'bash', tool_kind: 'shell', state: 'denied', subject: 'x', args: '', args_full: null, result: 'denied', result_full: null } as unknown as JournalEntry)
    journal.put({ ...step, type: 'thinking', id: 'y', cursor: 6, text: 'this', full: null })
    // Late, it is not written behind it either.
    say('x', 'tool', 26, ', and one more')
    say('y', 'thinking', 24, ' this')
    await vi.advanceTimersByTimeAsync(60)
    const steps = holdOf(journal, 't1').view.value.pieces.flatMap((piece) => (piece.kind === 'process' ? piece.steps : []))
    expect(steps).toMatchObject([{ id: 'x', result: 'denied' }, { id: 'y', text: 'this' }])
  })

  it('leaves nothing behind of what was being written when the turn was stopped', async () => {
    host([[1, 1, 2, null]])
    const journal = openJournal('s')
    await journal.load()
    journal.add({ session: 's', entry: 'half', type: 'reply', turn: 't1', commission: 'c1', offset: 0, text: 'half a wo' })
    journal.put({ type: 'turn', id: 't1', cursor: 1, rev: 9, at: 1, turn: 't1', commission: 'c1', ended_at: 2, end: 'stopped' })
    await vi.advanceTimersByTimeAsync(60)
    expect(holdOf(journal, 't1').view.value.pieces.map((piece) => piece.kind)).toEqual(['reply'])
    expect(holdOf(journal, 't1').view.value.pieces[0]).toMatchObject({ text: '2', draft: false })
  })

  it('writes nothing behind a turn that is over, though pieces of it still come', async () => {
    host([[1, 1, 2, null]])
    const journal = openJournal('s')
    await journal.load()
    const late = (): DeltaEvent => ({ session: 's', entry: 'half', type: 'reply', turn: 't1', commission: 'c1', offset: 0, text: 'half a wo' })
    const head = (rev: number, ended_at: number | null): JournalEntry => ({ type: 'turn', id: 't1', cursor: 1, rev, at: 1, turn: 't1', commission: 'c1', ended_at, end: ended_at ? 'stopped' : null })
    const written = () => holdOf(journal, 't1').view.value.pieces.map((piece) => (piece.kind === 'reply' ? piece.text : piece.kind))
    journal.put(head(9, 2))
    journal.add(late())
    await vi.advanceTimersByTimeAsync(60)
    expect(written()).toEqual(['2'])
    // Taken up again, it is written in again.
    journal.put(head(10, null))
    journal.add(late())
    await vi.advanceTimersByTimeAsync(60)
    expect(written()).toEqual(['2', 'half a wo'])
  })

  it('goes by the newer of the two, its first entry or its line in the table of contents, when it says whether a turn is over', async () => {
    host([[1, 1, 9]])
    const journal = openJournal('s')
    await journal.load()
    await journal.ensure('t1')
    const late = (entry: string) => journal.add({ session: 's', entry, type: 'reply', turn: 't1', commission: 'c1', offset: 0, text: 'and on' })
    const written = () => holdOf(journal, 't1').drafts.value.map((draft) => draft.id)
    // Taken up again while nothing was heard: its first entry lies before the page at the end.
    host([[1, 1, 12, null]])
    await journal.load()
    late('on')
    await vi.advanceTimersByTimeAsync(60)
    expect(written()).toEqual(['on'])
    // Over, by an entry that is newer than the table of contents.
    journal.put({ type: 'turn', id: 't1', cursor: 1, rev: 20, at: 1, turn: 't1', commission: 'c1', ended_at: 2, end: 'stopped' })
    late('off')
    await vi.advanceTimersByTimeAsync(60)
    expect(written()).toEqual([])
  })

  it('says where a piece in between was missed, and closes the hole when it is read', async () => {
    host([[1, 1, 2, null]])
    const journal = openJournal('s')
    await journal.load()
    const say = (offset: number, text: string) => journal.add({ session: 's', entry: 'r', type: 'reply', turn: 't1', commission: 'c1', offset, text })
    const read = (text: string, rev: number) => journal.put({ type: 'reply', id: 'r', cursor: 5, rev, at: 1, turn: 't1', commission: 'c1', text })
    const written = () => holdOf(journal, 't1').view.value.pieces.map((piece) => (piece.kind === 'reply' ? piece.text : '')).pop()
    say(0, 'abc')
    say(6, 'ghi')
    say(9, 'jkl')
    await vi.advanceTimersByTimeAsync(60)
    expect(written()).toBe('abc\n…\nghijkl')
    read('abc', 5)
    expect(written()).toMatch(/abc\n…\nghijkl$/)
    expect(written()).not.toContain('abcabc')
    read('abcdefg', 6)
    expect(written()).toMatch(/abcdefghijkl$/)
  })

  /** One that was there already, as it is after row `rev`. */
  const changed = (cursor: number, rev: number, text = 'changed'): JournalEntry => ({ type: 'reply', id: `t1:${cursor}`, cursor, rev, at: 1, turn: 't1', commission: 'c1', text })
  const textOf = (journal: ReturnType<typeof openJournal>, cursor: number) => holdOf(journal, 't1').entries.value.find((entry) => entry.cursor === cursor)

  it('has everything that changed, not only the newest: on as many pages as that takes, or not at all', async () => {
    host([[1, 1, 9, null]])
    const journal = openJournal('s')
    await journal.load()
    await journal.ensure('t1')
    vi.mocked(getOutline).mockResolvedValue({ turns: [{ ...outline(1, 1, 9), rev: 202, ended_at: null, end: null }], between: [], cursor: 0 })
    const page = (since: number): JournalChanges => (since < 201 ? { entries: [changed(3, 201)], next: 201 } : { entries: [changed(9, 202)], next: null })
    vi.mocked(getChanges).mockReset().mockImplementationOnce(async (_session, since) => page(since)).mockRejectedValueOnce(new Error('busy'))
    expect(await journal.load()).toBe(false)
    expect(textOf(journal, 3)).toMatchObject({ text: '3' })
    vi.mocked(getChanges).mockImplementation(async (_session, since) => page(since))
    expect(await journal.load()).toBe(true)
    expect(vi.mocked(getChanges).mock.calls.map(([, since]) => since)).toEqual([9, 201, 9, 201])
    expect([textOf(journal, 3), textOf(journal, 9)]).toMatchObject([{ text: 'changed' }, { text: 'changed' }])
    expect(holdOf(journal, 't1').loaded.value).toBe(true)
  })

  it('has whoever asks for a turn that is being read wait until it is here', async () => {
    host([[1, 1, 9, null]])
    const journal = openJournal('s')
    await journal.load()
    const slow = holdBack()
    const first = journal.ensure('t1')
    await vi.advanceTimersByTimeAsync(0)
    let here = false
    const second = journal.ensure('t1').then(() => { here = holdOf(journal, 't1').loaded.value })
    await vi.advanceTimersByTimeAsync(0)
    expect(here).toBe(false)
    for (let at = 0; at < 4; at += 1) {
      slow[at]?.()
      await vi.advanceTimersByTimeAsync(0)
    }
    await Promise.all([first, second])
    expect(here).toBe(true)
  })

  it('is not taken back by a page that was on its way when something was missed', async () => {
    host([[1, 1, 9, null]])
    const journal = openJournal('s')
    await journal.load()
    const slow = holdBack()
    const reading = journal.ensure('t1')
    await vi.advanceTimersByTimeAsync(0)
    vi.mocked(getChanges).mockResolvedValue({ entries: [changed(3, 201), changed(9, 202)], next: null })
    vi.mocked(getOutline).mockResolvedValue({ turns: [{ ...outline(1, 1, 9), rev: 202, ended_at: null, end: null }], between: [], cursor: 0 })
    await journal.load()
    for (let at = 0; at < 4; at += 1) {
      slow[at]?.()
      await vi.advanceTimersByTimeAsync(0)
    }
    await reading
    expect(textOf(journal, 3)).toMatchObject({ text: 'changed' })
    expect(rowsOf(journal, 't1')).toEqual(range(1, 9))
    expect(holdOf(journal, 't1').loaded.value).toBe(true)
  })

  it('asks for what was missed while it was being read for the first time', async () => {
    host([[1, 1, 3, null]])
    const slow = holdBack()
    const journal = openJournal('s')
    const reading = journal.load()
    await vi.advanceTimersByTimeAsync(0)
    vi.mocked(getChanges).mockResolvedValue({ entries: [changed(2, 8)], next: null })
    const catching = journal.load()
    slow[0]!()
    expect(await reading).toBe(true)
    expect(await catching).toBe(true)
    expect(textOf(journal, 2)).toMatchObject({ text: 'changed' })
    expect(getChanges).toHaveBeenCalledTimes(1)
  })

  it('is as far as the latest that anything in it says', async () => {
    host([[1, 1, 3, null]])
    const journal = openJournal('s')
    expect(journal.last.value).toBe(0)
    await journal.load()
    expect(journal.last.value).toBe(3)
    // How a turn ended comes later than any entry that is drawn.
    journal.put({ type: 'turn', id: 't1', cursor: 1, rev: 8, at: 1, turn: 't1', commission: 'c1', ended_at: 2, end: 'done' })
    expect(journal.last.value).toBe(8)
  })

  it('has what stands between two turns from the start, in its place', async () => {
    const line = (cursor: number): JournalEntry => ({ type: 'compacted', id: `x${cursor}`, cursor, rev: cursor, at: 1, turn: null, commission: null, tokens_before: 9, summary: 's' })
    host([[1, 5, 8], [2, 10, 15], [3, 17, 19]])
    const answer = vi.mocked(getOutline).getMockImplementation()!
    vi.mocked(getOutline).mockImplementation(async (session) => ({ ...await answer(session), between: [line(1), line(9)], cursor: 0 }))
    const journal = openJournal('s')
    await journal.load()
    expect(journal.turns.value.map((turn) => turn.id)).toEqual(['between:x1', 't1', 'between:x9', 't2', 't3'])
  })

  it('sees that the page at the end is older than the table of contents, and reads the rest', async () => {
    host([[1, 1, 3, null]])
    vi.mocked(getOutline).mockResolvedValue({ turns: [{ ...outline(1, 1, 4), ended_at: null, end: null }], between: [], cursor: 0 })
    const journal = openJournal('s')
    await journal.load()
    expect(holdOf(journal, 't1').loaded.value).toBe(false)
    host([[1, 1, 4, null]])
    await journal.ensure('t1')
    expect(rowsOf(journal, 't1')).toEqual(range(1, 4))
    expect(holdOf(journal, 't1').loaded.value).toBe(true)
  })

  it('ends where the host has no more to give, and does not ask forever', async () => {
    vi.mocked(getOutline).mockResolvedValue({ turns: [outline(1, 5, 90)], between: [], cursor: 0 })
    vi.mocked(getJournal).mockResolvedValue({ entries: [], before: 40 })
    const journal = openJournal('s')
    await journal.load()
    vi.mocked(getJournal).mockClear()
    await journal.ensure('t1')
    expect(vi.mocked(getJournal).mock.calls.length).toBeLessThan(4)
    expect(holdOf(journal, 't1').loaded.value).toBe(true)
  })

  it('puts what is written in the place of what was being written: one block, never two', async () => {
    vi.mocked(getOutline).mockResolvedValue({ turns: [], between: [], cursor: 0 })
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
    const delta = (offset: number, text: string): DeltaEvent => ({ session: 's', entry: 'r5', type: 'reply', turn: 't5', commission: 'c5', offset, text })
    journal.add(delta(0, 'half '))
    journal.put({ type: 'reply', id: 'r5', cursor: 52, rev: 52, at: 5, turn: 't5', commission: 'c5', text: 'half ' })
    journal.add(delta(5, 'a word'))
    await vi.advanceTimersByTimeAsync(60)
    const last = journal.turns.value[journal.turns.value.length - 1]!.view.value
    expect(last.pieces).toMatchObject([{ kind: 'reply', text: 'half a word', draft: true }])
  })

  describe('what was said while nothing was under way', () => {
    const word = (turn: string | null, rev: number): JournalEntry => ({ type: 'brief', id: 'b9', cursor: 50, rev, at: 9, turn, commission: 'c9', from: 'user', human: true, text: 'the kitchen first' })
    const head: JournalEntry = { type: 'turn', id: 't9', cursor: 50, rev: 55, at: 9, turn: 't9', commission: 'c9', ended_at: null, end: null }
    const where = (journal: ReturnType<typeof openJournal>) => journal.turns.value.filter((turn) => turn.entries.value.some((entry) => entry.id === 'b9')).map((turn) => turn.id)
    it('goes into the turn that begins next, and stands nowhere else any more', async () => {
      const journal = openJournal('s')
      await journal.load()
      journal.put(word(null, 50))
      expect(where(journal)).toEqual(['between:b9'])
      journal.put(head)
      journal.put(word('t9', 55))
      expect(where(journal)).toEqual(['t9'])
      expect(journal.turns.value.some((turn) => turn.id === 'between:b9')).toBe(false)
    })
    it('does not come back out of it with an answer that is older', async () => {
      const journal = openJournal('s')
      await journal.load()
      journal.put(head)
      journal.put(word('t9', 55))
      vi.mocked(getOutline).mockResolvedValue({ turns: [1, 2, 3, 4].map((at) => outline(at, at * 10, at * 10 + 2)), between: [word(null, 50)], cursor: 52 })
      vi.mocked(getChanges).mockResolvedValue({ entries: [word(null, 50)], next: null })
      expect(await journal.load()).toBe(true)
      expect(where(journal)).toEqual(['t9'])
    })
  })
  it('says which commissions wait in the queue: until a turn of theirs begins, however many they had before', async () => {
    const journal = openJournal('s')
    await journal.load()
    const queued = (commission: string, cursor: number): JournalEntry => ({ type: 'notice', id: `${commission}:q`, cursor, rev: cursor, at: 9, turn: null, commission, code: 'queued', level: 'info' })
    expect([...journal.queued.value]).toEqual([])
    journal.put(queued('c9', 50))
    // Taken up again after it had ended.
    journal.put(queued('c4', 51))
    expect([...journal.queued.value].sort()).toEqual(['c4', 'c9'])
    journal.put({ type: 'turn', id: 't9', cursor: 55, rev: 55, at: 9, turn: 't9', commission: 'c9', ended_at: null, end: null })
    expect([...journal.queued.value]).toEqual(['c4'])
  })
  it('no longer has a word that was taken back in the midst of a turn, once it is told so, and is not told it anew by an older answer', async () => {
    const journal = openJournal('s')
    await journal.load()
    const word = (rev: number, more: object = {}): JournalEntry => ({ type: 'brief', id: 'c4:42', cursor: 42, rev, at: 9, turn: 't4', commission: 'c4', from: 'user', human: true, text: '先称厨房', ...more })
    journal.put(word(42, { unheard: true }))
    const shown = () => journal.turns.value.find((turn) => turn.id === 't4')!.view.value
    const texts = () => [...shown().briefs, ...shown().pieces.flatMap((piece) => (piece.kind === 'brief' ? [piece.entry] : []))].map((entry) => entry.text)
    expect(texts()).toContain('先称厨房')
    expect(journal.said().map((entry) => entry.id)).toContain('c4:42')
    vi.mocked(getChanges).mockResolvedValue({ entries: [word(60, { gone: true, text: '' })], next: null })
    expect(await journal.load()).toBe(true)
    expect(texts()).not.toContain('先称厨房')
    expect(texts()).not.toContain('')
    expect(journal.said().map((entry) => entry.id)).not.toContain('c4:42')
    journal.put(word(50))
    expect(texts()).not.toContain('先称厨房')
  })
  describe('what went to another session', () => {
    const ids = (journal: ReturnType<typeof openJournal>) => journal.turns.value.map((turn) => turn.id)
    const told = (which: number[], cursor: number, between: JournalEntry[] = []) =>
      vi.mocked(getOutline).mockResolvedValue({ turns: which.map((at) => outline(at, at * 10, at * 10 + 2)), between, cursor })
    it('is gone once the table of contents is read anew, also where it was the latest, and what stood between turns', async () => {
      const line: JournalEntry = { type: 'notice', id: 'n5', cursor: 45, rev: 45, at: 5, turn: null, commission: 'c5', code: 'queued', level: 'info' }
      told([1, 2, 3, 4], 60, [line])
      const journal = openJournal('s')
      await journal.load()
      expect(ids(journal)).toEqual(['t1', 't2', 't3', 't4', 'between:n5'])
      vi.mocked(getChanges).mockResolvedValue({ entries: [], next: null })
      told([1, 3], 70)
      expect(await journal.load()).toBe(true)
      expect(ids(journal)).toEqual(['t1', 't3'])
    })
    it('does not come back with a word that was said in it and not drawn yet', async () => {
      told([1, 2], 60)
      const journal = openJournal('s')
      await journal.load()
      journal.add({ session: 's', entry: 't2:9', type: 'reply', turn: 't2', commission: 'c', offset: 0, text: '还有' })
      vi.mocked(getChanges).mockResolvedValue({ entries: [], next: null })
      vi.mocked(getOutline).mockResolvedValueOnce({ turns: [outline(1, 10, 12)], between: [], cursor: 70 })
      await journal.load()
      await vi.advanceTimersByTimeAsync(80)
      expect(ids(journal)).toEqual(['t1'])
    })
    it('does not come back with an answer from before: a page, a table of contents, or what was pushed again', async () => {
      told([1, 2, 3, 4], 60)
      const journal = openJournal('s')
      await journal.load()
      const at = (cursor: number) => ({ turns: [1, 3, 4].map((each) => outline(each, each * 10, each * 10 + 2)), between: [], cursor })
      // Read for the third one, and has the second one in it as well.
      let page!: (value: JournalPage) => void
      vi.mocked(getJournal).mockReturnValueOnce(new Promise((done) => { page = done }))
      const reading = journal.ensure('t3')
      vi.mocked(getChanges).mockResolvedValue({ entries: [], next: null })
      let old!: (value: Awaited<ReturnType<typeof getOutline>>) => void
      vi.mocked(getOutline).mockReturnValueOnce(new Promise((done) => { old = done })).mockResolvedValueOnce(at(70))
      const first = journal.load()
      expect(await journal.load()).toBe(true)
      expect(ids(journal)).toEqual(['t1', 't3', 't4'])
      page({ entries: structuredClone(all.filter((entry) => entry.cursor < 33)), before: null })
      await reading
      old({ turns: [1, 2, 3, 4].map((each) => outline(each, each * 10, each * 10 + 2)), between: [], cursor: 60 })
      await first
      for (const entry of turnEntries(2)) journal.put(entry)
      expect(ids(journal)).toEqual(['t1', 't3', 't4'])
      expect(journal.turns.value[1]!.view.value.pieces).toHaveLength(1)
      // Given back to it, it is newer than that.
      for (const entry of turnEntries(2)) journal.put({ ...entry, rev: 80 })
      expect(ids(journal)).toEqual(['t1', 't2', 't3', 't4'])
    })
    it('is not what began while the answer was on its way, nor what is being written and has no entry yet', async () => {
      const journal = openJournal('s')
      await journal.load()
      vi.mocked(getChanges).mockResolvedValue({ entries: [], next: null })
      journal.put({ type: 'turn', id: 't5', cursor: 80, rev: 80, at: 5, turn: 't5', commission: 'c5', ended_at: null, end: null })
      journal.add({ session: 's', entry: 'r6', type: 'reply', turn: 't6', commission: 'c6', offset: 0, text: 'so' })
      vi.advanceTimersByTime(50)
      // As of a row before that turn.
      told([1, 2, 3, 4], 70)
      expect(await journal.load()).toBe(true)
      expect(ids(journal)).toEqual(['t1', 't2', 't3', 't4', 't5', 't6'])
    })
  })

  it('keeps what happened between turns as a line of its own', async () => {
    vi.mocked(getOutline).mockResolvedValue({ turns: [], between: [], cursor: 0 })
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
