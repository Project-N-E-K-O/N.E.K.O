/**
 * What happened in one session, held for as long as it is shown.
 *
 * The table of contents comes first, so that a long session has its length at once; the entries of
 * its turns are read as they come near the screen (`ensure`), and what is pushed is put in place.
 * Each turn is kept apart: a word arriving in one is not drawn anew in the others.
 */
import { computed, ref, shallowReactive, shallowRef } from 'vue'
import type { ComputedRef, Ref, ShallowRef } from 'vue'
import { getChanges, getJournal, getOutline } from './client'
import { turnView } from './turns'
import type { Draft, TurnView } from './turns'
import type { BriefEntry, Counted, DeltaEvent, JournalChanges, JournalEntry, JournalOutline, JournalPage, TurnOutline } from './types'

export interface TurnHold {
  id: string
  outline: ShallowRef<TurnOutline | null>
  entries: ShallowRef<JournalEntry[]>
  drafts: ShallowRef<Draft[]>
  /** When something of a reply or a thought was heard last: an entry says when it began, and one still being written is on record only once it is whole. */
  lastWord: Ref<number>
  /** Everything it holds has been read, as far as its line in the table of contents tells. */
  loaded: ComputedRef<boolean>
  failed: Ref<boolean>
  view: ComputedRef<TurnView>
  first: () => number
}
/** What stands between two turns, a line of its own in the list. */
const BETWEEN = 'between:'
/** From which row to which everything was read. */
interface Stretch { from: number; to: number }
interface Held extends TurnHold {
  /** The line it was read by as far as there was anything to read: whatever that line says, asking again brings nothing new. */
  checked: ShallowRef<TurnOutline | null>
  /** Its entries were there once: they stay on the screen while they are read again. */
  drawn: Ref<boolean>
}

export interface Journal {
  session: string
  turns: ComputedRef<TurnHold[]>
  ready: Ref<boolean>
  /** Why it could not be read, while nothing of it is there. */
  failed: Ref<unknown>
  /** At first, read the table of contents and what is at the end; after something was missed, and while nothing is pushed, what changed since. Whether that worked. */
  load: () => Promise<boolean>
  ensure: (turn: string) => Promise<void>
  put: (entry: JournalEntry) => void
  add: (delta: DeltaEvent) => void
  /** The latest row that anything here has in it. */
  last: ComputedRef<number>
  /** What the user said, of what was read so far. */
  said: () => BriefEntry[]
  /** The commissions that wait for their turn, by what the host says of that: it was put into the queue, and no turn of it has begun since. */
  queued: ComputedRef<ReadonlySet<string>>
  /** From where on everything is here: what is older has been on record for long. */
  since: () => number
  close: () => void
}

const newest = (entries: readonly JournalEntry[]) => entries.reduce((most, entry) => Math.max(most, entry.rev), 0)
/** How much there is of the text that comes in pieces: of a preview, of what it is a preview of. A step that is over has all of it, also where that is less than was written on the way. */
function lengthOf(entry: JournalEntry): number {
  if ((entry.type === 'tool' || entry.type === 'thinking') && entry.ended_at !== null) return Infinity
  if (entry.type === 'tool') return entry.result_size ?? entry.result_full?.size ?? entry.result.length
  if (entry.type === 'thinking') return entry.full?.size ?? entry.text.length
  return entry.type === 'reply' ? entry.text.length : 0
}

/**
 * Answers and what is pushed come in any order. Nothing here keeps count of which was first: every entry and
 * every line of the table of contents says how new it is (`rev`), every piece of a text where it belongs
 * (`offset`), and there is one way in for each (`place`, `putOutline`, `flush`). What was missed is not guessed
 * at: the host is asked what changed since the newest that was read.
 *
 * `heard`: something was read, or the user's own words came in. `anew`: its own program wrote it anew from the beginning
 * (one the user has in another program, went back in there, say). What is here is of before, and is closed; another is to be opened.
 */
export function openJournal(session: string, heard: () => void = () => {}, anew: () => void = () => {}): Journal {
  const holds = shallowReactive(new Map<string, Held>())
  const ready = ref(false)
  const failed = shallowRef<unknown>(null)
  const loading = new Map<string, Promise<void>>()
  let waiting: DeltaEvent[] = []
  let closed = false
  let epoch: number | null = null
  /** Whether an answer goes with what is here: with one of a later writing nothing here does. Asked of every one, however it came to be asked for. */
  function goesOn({ epoch: now = 0 }: Counted): boolean {
    if (closed) return false
    epoch ??= now
    if (now === epoch) return true
    closed = true
    anew()
    return false
  }
  /** What was read of the session, in order; what lies between two stretches was not. What is pushed is not counted in: it is read again at worst. */
  const read = shallowRef<Stretch[]>([])
  function cover(from: number, to: number) {
    if (from > to) return
    const joined = read.value.filter((each) => each.from <= to + 1 && from <= each.to + 1)
    const apart = read.value.filter((each) => !joined.includes(each))
    read.value = [...apart, { from: Math.min(from, ...joined.map((each) => each.from)), to: Math.max(to, ...joined.map((each) => each.to)) }].sort((a, b) => a.from - b.from)
  }

  /** `looked`: it begins while the page looks on, and is on the screen from its first word. */
  function hold(id: string, looked = false): Held {
    const had = holds.get(id)
    if (had) return had
    const outline = shallowRef<TurnOutline | null>(null)
    const entries = shallowRef<JournalEntry[]>([])
    const drafts = shallowRef<Draft[]>([])
    const lastWord = ref(0)
    const checked = shallowRef<TurnOutline | null>(null)
    const drawn = ref(looked && ready.value)
    const loaded = computed(() => {
      const told = outline.value
      // One that is not in the table of contents began while the page looks on: nothing of it is missing.
      if (!told || checked.value === told) return true
      // Everything between its ends was read, and as new as its line is: it goes on at its end, and changes in its midst.
      return read.value.some((each) => each.from <= told.first && each.to >= told.last) && newest(entries.value) >= told.rev
    })
    const made: Held = {
      id, outline, entries, drafts, lastWord, loaded, checked, drawn, failed: ref(false),
      view: computed(() => turnView(id, entries.value, drafts.value, outline.value, drawn.value || loaded.value)),
      first: () => outline.value?.first ?? entries.value[0]?.cursor ?? Number.MAX_SAFE_INTEGER,
    }
    holds.set(id, made)
    return made
  }
  const turns = computed(() => [...holds.values()].sort((a, b) => a.first() - b.first()))
  const turnOf = (delta: DeltaEvent) => delta.turn ?? `${BETWEEN}${delta.entry}`
  const homeOf = (entry: JournalEntry) => (entry.type === 'turn' ? entry.id : entry.turn ?? `${BETWEEN}${entry.id}`)

  /**
   * What was said, or came back, while nothing was under way stands between two turns until the next one begins, which has it
   * from there on. It is in one place: whether this is how it was before that.
   */
  function overtaken(entry: JournalEntry): boolean {
    if (entry.turn === null) return [...holds.values()].some((each) => !isBetween(each.id) && each.entries.value.some((other) => other.id === entry.id))
    holds.delete(`${BETWEEN}${entry.id}`)
    return false
  }
  /** As of which row the table of contents is. */
  let listed = 0
  /** What is no newer than that and not in it is not of this session any more: an answer from before that does not bring it back. */
  const isGone = (entry: JournalEntry) => entry.rev <= listed && !holds.has(homeOf(entry))
  /** The one way in for an entry, pushed or read: it never takes the place of a newer state of itself. */
  function place(entry: JournalEntry, looked = false) {
    // What came in pieces before it is put where it belongs first.
    if (waiting.length) flush()
    if (overtaken(entry) || isGone(entry)) return
    const mine = hold(homeOf(entry), looked)
    const list = mine.entries.value
    const at = list.findIndex((each) => each.id === entry.id)
    if (at >= 0) {
      if (list[at]!.rev >= entry.rev) return
      mine.entries.value = list.map((each, index) => (index === at ? entry : each))
    } else {
      let index = list.length
      while (index > 0 && list[index - 1]!.cursor > entry.cursor) index -= 1
      mine.entries.value = [...list.slice(0, index), entry, ...list.slice(index)]
    }
    // Of what came in pieces, only what the entry does not have yet stays. A turn that is over has nothing left that is being written.
    if (mine.drafts.value.length) {
      mine.drafts.value = entry.type === 'turn' && entry.ended_at !== null ? [] : mine.drafts.value.flatMap((draft) => {
        if (draft.id !== entry.id) return [draft]
        const text = draft.text.slice(Math.max(0, lengthOf(entry) - draft.from))
        return text ? [{ ...draft, text, from: Math.max(draft.from, lengthOf(entry)) }] : []
      })
    }
  }
  function put(entry: JournalEntry) {
    place(entry, true)
    // More of a reply is on record now. When that was the entry does not say, and the words themselves may have been missed.
    const mine = entry.type === 'reply' ? holds.get(homeOf(entry)) : undefined
    if (mine) mine.lastWord.value = Date.now() / 1000
    if (entry.type === 'brief' && entry.from === 'user') heard()
  }
  /** What is whole now stays on the screen from here on. */
  function arrived() {
    for (const each of holds.values()) if (each.loaded.value) each.drawn.value = true
    heard()
  }
  /** `before`: the page was read from there back; without, it is the one at the end. */
  function putPage(page: JournalPage, before?: number) {
    for (const entry of page.entries) place(entry)
    cover(page.before === null ? 0 : page.entries[0]?.cursor ?? Number.MAX_SAFE_INTEGER, before === undefined ? newest(page.entries) : before - 1)
    arrived()
  }
  function putOutline(answer: JournalOutline) {
    if (answer.cursor < listed) return
    // What is no newer than the answer and not in it is not of this session any more: its commission went to another one.
    const told = new Set([...answer.turns.map((each) => each.turn), ...answer.between.map(homeOf)])
    for (const each of holds.values()) {
      const at = Math.max(each.outline.value?.rev ?? 0, newest(each.entries.value))
      if (!at || at > answer.cursor || told.has(each.id)) continue
      holds.delete(each.id)
      // Nor is what was said in it a moment ago drawn any more: it would begin it anew.
      waiting = waiting.filter((delta) => turnOf(delta) !== each.id)
    }
    for (const each of answer.turns) {
      const mine = hold(each.turn)
      // What could not be read is tried again.
      mine.failed.value = false
      const had = mine.outline.value
      // As new as the one that is here, it tells one thing more: that nobody is at work on it any more, its host having gone away.
      if (!had || had.rev < each.rev || (had.rev === each.rev && had.running && !each.running)) mine.outline.value = each
    }
    for (const entry of answer.between) place(entry)
    listed = answer.cursor
  }

  // Words come faster than the screen is drawn: they are gathered until it is.
  let timer: ReturnType<typeof setTimeout> | null = null
  const DRAW_MS = 40
  /** The one way in for a piece of a text: put behind what is there already, without what is there already. */
  function flush() {
    if (timer) clearTimeout(timer)
    timer = null
    const now = waiting
    waiting = []
    const byTurn = new Map<string, DeltaEvent[]>()
    for (const delta of now) {
      const key = turnOf(delta)
      byTurn.set(key, [...(byTurn.get(key) ?? []), delta])
    }
    for (const [id, list] of byTurn) {
      const mine = hold(id, true)
      // Over, by the newer of the two that say so, nothing is written in it any more: this was on its way still.
      const head = mine.entries.value.find((each) => each.type === 'turn')
      const told = mine.outline.value
      if ((head && head.rev >= (told?.rev ?? 0) ? head : told)?.ended_at) continue
      const drafts = [...mine.drafts.value]
      if (list.some((delta) => delta.type !== 'tool')) mine.lastWord.value = Date.now() / 1000
      for (const delta of list) {
        const at = drafts.map((draft) => draft.id).lastIndexOf(delta.entry)
        const had = drafts[at]
        const entry = mine.entries.value.find((each) => each.id === delta.entry)
        const end = had ? had.from + had.text.length : entry ? lengthOf(entry) : 0
        const text = delta.text.slice(Math.max(0, end - delta.offset))
        if (!text) continue
        if (had && delta.offset <= end) drafts[at] = { ...had, text: had.text + text }
        else drafts.push({ id: delta.entry, type: delta.type, text, from: Math.max(end, delta.offset), at: Date.now() / 1000 })
      }
      mine.drafts.value = drafts
    }
  }
  function add(delta: DeltaEvent) {
    waiting.push(delta)
    timer ??= setTimeout(flush, DRAW_MS)
  }

  /** Whatever changed up to this row is here, or lies where nothing was read yet. */
  let known = 0
  async function begin() {
    const [outline, page] = await Promise.all([getOutline(session), getJournal(session)])
    if (!goesOn(outline) || !goesOn(page)) return
    known = newest(page.entries)
    putOutline(outline)
    putPage(page)
    ready.value = true
  }
  /** What changed since then: all of it, or nothing. The table of contents is read first, so that nothing it tells of is missing. */
  async function follow() {
    const outline = await getOutline(session)
    if (!goesOn(outline)) return
    const from = known
    const changed: JournalEntry[] = []
    for (let since: number | null = from; since !== null;) {
      const more: JournalChanges = await getChanges(session, since)
      if (!goesOn(more)) return
      changed.push(...more.entries)
      since = more.next !== null && more.next > since ? more.next : null
    }
    for (const entry of changed) place(entry)
    cover(from + 1, newest(changed))
    known = Math.max(known, newest(changed))
    putOutline(outline)
    arrived()
  }
  let first: Promise<void> | null = null
  async function load(): Promise<boolean> {
    try {
      if (first) {
        // Still on its way, it may have been asked for before what was missed just now.
        await first
        await follow()
      } else {
        first = begin()
        first.catch(() => { first = null })
        await first
      }
      failed.value = null
      return true
    } catch (failure) {
      if (!closed && !ready.value) failed.value = failure
      return false
    }
  }
  /** Have all of a turn; done once it is here, whoever asked for it first. */
  function ensure(turn: string): Promise<void> {
    const going = loading.get(turn)
    if (going) return going
    const reading = fill(turn).finally(() => loading.delete(turn))
    loading.set(turn, reading)
    return reading
  }
  async function fill(turn: string) {
    // Again where more of it became known on the way.
    for (;;) {
      const mine = holds.get(turn)
      const outline = mine?.outline.value
      if (closed || !mine || !outline || mine.loaded.value) return
      mine.failed.value = false
      try {
        // To its beginning, however long it is.
        let before: number | null = outline.last + 1
        while (before !== null && before > outline.first && !mine.loaded.value) {
          const page: JournalPage = await getJournal(session, before)
          if (!goesOn(page)) return
          putPage(page, before)
          before = page.before !== null && page.before < before ? page.before : null
        }
        if (!mine.loaded.value) mine.checked.value = outline
        mine.drawn.value = true
      } catch {
        mine.failed.value = true
        return
      }
    }
  }
  return {
    session, turns, ready, failed, load, ensure, put, add,
    last: computed(() => [...holds.values()].reduce((most, each) => Math.max(most, each.outline.value?.rev ?? 0, newest(each.entries.value)), 0)),
    said: () => turns.value.flatMap((each) => each.entries.value.filter((entry): entry is BriefEntry => entry.type === 'brief' && entry.from === 'user' && !entry.gone)),
    queued: computed(() => {
      const waits = new Map<string, number>()
      for (const { id, entries } of holds.values()) {
        if (!isBetween(id)) continue
        for (const entry of entries.value) if (isQueued(entry) && entry.commission) waits.set(entry.commission, Math.max(waits.get(entry.commission) ?? 0, entry.cursor))
      }
      if (!waits.size) return new Set<string>()
      for (const { id, outline, entries } of holds.values()) {
        const commission = isBetween(id) ? null : outline.value?.commission ?? entries.value[0]?.commission
        const at = commission && waits.get(commission)
        if (at && Math.max(outline.value?.rev ?? 0, newest(entries.value)) > at) waits.delete(commission)
      }
      return new Set(waits.keys())
    }),
    since: () => read.value[read.value.length - 1]?.from ?? 0,
    close: () => {
      closed = true
      if (timer) clearTimeout(timer)
    },
  }
}
/** Under what stands what was said in no turn. */
export const betweenOf = (entry: string) => `${BETWEEN}${entry}`
export const isBetween = (turn: string) => turn.startsWith(BETWEEN)
/** That it was put into the queue: said under the words that wait there, for as long as they do, and nowhere else. */
export const isQueued = (entry: JournalEntry) => entry.type === 'notice' && entry.code === 'queued'
