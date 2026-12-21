/**
 * What happened in one session, held for as long as it is shown.
 *
 * The table of contents comes first, so that a long session has its length at once; the entries of
 * its turns are read as they come near the screen (`ensure`), and what is pushed is put in place.
 * Each turn is kept apart: a word arriving in one is not drawn anew in the others.
 */
import { computed, ref, shallowReactive, shallowRef } from 'vue'
import type { ComputedRef, Ref, ShallowRef } from 'vue'
import { getJournal, getOutline } from './client'
import { turnView } from './turns'
import type { Draft, TurnView } from './turns'
import type { BriefEntry, DeltaEvent, JournalEntry, JournalPage, TurnOutline } from './types'

export interface TurnHold {
  id: string
  outline: ShallowRef<TurnOutline | null>
  entries: ShallowRef<JournalEntry[]>
  drafts: ShallowRef<Draft[]>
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
  read: ShallowRef<Stretch | null>
  /** The line it was read by to its beginning: whatever that line says, asking again brings nothing new. */
  checked: ShallowRef<TurnOutline | null>
  /** Its entries were there once: they stay on the screen while they are read again. */
  drawn: Ref<boolean>
}

export interface Journal {
  session: string
  turns: ComputedRef<TurnHold[]>
  ready: Ref<boolean>
  failed: Ref<unknown>
  load: () => Promise<void>
  /** Read again what is at the end: after something was missed, or while nothing is pushed. */
  refresh: () => Promise<void>
  ensure: (turn: string) => Promise<void>
  put: (entry: JournalEntry) => void
  add: (delta: DeltaEvent) => void
  /** The row the last entry begins with. */
  last: () => number
  /** What the user said, of what was read so far. */
  said: () => BriefEntry[]
  /** Where the page at the end begins: what is older has been on record for long. */
  since: () => number
  /** Up to which row of the session it is known to hold what the list of sessions says of it. */
  reached: Ref<number>
  /** It was pushed, on the same connection, that the session came to here. */
  reach: (cursor: number) => void
  /** Something was missed: what is pushed from now on does not go on from what was read. `refresh` mends it. */
  miss: () => void
  close: () => void
}

/** What goes on around a journal. */
export interface Around {
  /** Something was read, or the user's own words came in. */
  heard: () => void
  /** The session's last row as the list has it. */
  listed: () => number
}

export function openJournal(session: string, around: Partial<Around> = {}): Journal {
  const heard = around.heard ?? (() => {})
  const listed = around.listed ?? (() => 0)
  const holds = shallowReactive(new Map<string, Held>())
  const ready = ref(false)
  const failed = shallowRef<unknown>(null)
  const loading = new Set<string>()
  let waiting: DeltaEvent[] = []
  let closed = false
  let tail = 0
  const reached = ref(0)
  // Whatever is pushed and whatever is asked for has its number: what is older never takes the place of what is
  // newer, in whatever order the answers come.
  let beat = 0
  const stamps = new Map<string, number>()
  let endAt = 0
  let told = 0
  /** Since when something may have been missed: what is pushed does not go on from what was read, until the end was asked for again. */
  let holeAt = 0

  function hold(id: string): Held {
    const had = holds.get(id)
    if (had) return had
    const outline = shallowRef<TurnOutline | null>(null)
    const entries = shallowRef<JournalEntry[]>([])
    const drafts = shallowRef<Draft[]>([])
    const read = shallowRef<Stretch | null>(null)
    const checked = shallowRef<TurnOutline | null>(null)
    const drawn = ref(ready.value)
    const loaded = computed(() => {
      const told = outline.value
      // One that is not in the table of contents began while the page looks on: nothing of it is missing.
      if (!told || checked.value === told) return true
      if (!read.value || read.value.from > told.first || read.value.to < told.last) return false
      // It ended since it was read. Its first entry says so, and that may lie before the page that was read again.
      return told.end === null || entries.value.every((entry) => entry.type !== 'turn' || entry.end !== null)
    })
    const made: Held = {
      id, outline, entries, drafts, loaded, read, checked, drawn, failed: ref(false),
      view: computed(() => turnView(id, entries.value, drafts.value, outline.value, drawn.value || loaded.value)),
      first: () => outline.value?.first ?? entries.value[0]?.cursor ?? Number.MAX_SAFE_INTEGER,
    }
    holds.set(id, made)
    return made
  }
  const turns = computed(() => [...holds.values()].sort((a, b) => a.first() - b.first()))
  const homeOf = (entry: JournalEntry) => (entry.type === 'turn' ? entry.id : entry.turn ?? `${BETWEEN}${entry.id}`)

  /** What was pushed. */
  function put(entry: JournalEntry) {
    stamps.set(entry.id, ++beat)
    const mine = place(entry)
    // Nothing was missed since the last one: what was read goes on to here.
    if (!holeAt) mine.read.value = mine.read.value ? { from: mine.read.value.from, to: Math.max(mine.read.value.to, entry.cursor) } : { from: entry.cursor, to: entry.cursor }
    if (entry.type === 'brief' && entry.from === 'user') heard()
  }
  function place(entry: JournalEntry): Held {
    const mine = hold(homeOf(entry))
    const list = mine.entries.value
    const at = list.findIndex((each) => each.id === entry.id)
    if (at >= 0) mine.entries.value = list.map((each, index) => (index === at ? entry : each))
    else {
      let index = list.length
      while (index > 0 && list[index - 1]!.cursor > entry.cursor) index -= 1
      mine.entries.value = [...list.slice(0, index), entry, ...list.slice(index)]
    }
    // The entry has everything that was pushed before it: what was gathered of it goes, on the screen and off it.
    if (mine.drafts.value.some((draft) => draft.id === entry.id)) mine.drafts.value = mine.drafts.value.filter((draft) => draft.id !== entry.id)
    if (waiting.length) waiting = waiting.filter((delta) => delta.entry !== entry.id)
    // A turn that is over has nothing left that is being written.
    if (entry.type === 'turn' && entry.ended_at !== null) mine.drafts.value = []
    return mine
  }
  /** What came in pieces and is not in the page yet: the page was made before it was written. */
  function restOf(entry: JournalEntry, had: JournalEntry | undefined): Draft | null {
    if (entry.type !== 'reply' && entry.type !== 'thinking' && entry.type !== 'tool') return null
    const draft = holds.get(homeOf(entry))?.drafts.value.find((each) => each.id === entry.id)
    const more = waiting.filter((delta) => delta.entry === entry.id)
    if (!draft && !more.length) return null
    const textOf = (each: JournalEntry | undefined) => (each?.type === 'tool' ? each.result : each?.type === 'reply' || each?.type === 'thinking' ? each.text : '')
    const all = [textOf(had), draft?.text ?? '', ...more.map((delta) => delta.text)].join('')
    const said = textOf(entry)
    // Of what a command prints, the page may have the last part only.
    const at = !said || all.startsWith(said) ? 0 : entry.type === 'tool' ? all.lastIndexOf(said) : -1
    const text = at < 0 ? '' : all.slice(at + said.length)
    return text ? { id: entry.id, type: entry.type, text, at: draft?.at ?? Date.now() / 1000 } : null
  }
  /** `began`: its number. `before`: the page was read from there back; without, it is the one at the end. */
  function putPage(page: JournalPage, began: number, before?: number) {
    for (const entry of page.entries) {
      if ((stamps.get(entry.id) ?? 0) > began) continue
      stamps.set(entry.id, began)
      // What is there already stays, with what is being written after it.
      const had = holds.get(homeOf(entry))?.entries.value.find((each) => each.id === entry.id)
      if (had && JSON.stringify(had) === JSON.stringify(entry)) continue
      const rest = restOf(entry, had)
      const mine = place(entry)
      if (rest) mine.drafts.value = [...mine.drafts.value, rest]
    }
    const from = page.before === null ? 0 : page.entries[0]?.cursor ?? Number.MAX_SAFE_INTEGER
    if (before === undefined) tail = from
    for (const each of holds.values()) {
      const told = each.outline.value
      if (!told || told.last < from || (before !== undefined && told.first >= before)) continue
      const to = before === undefined ? Math.max(told.last, page.entries[page.entries.length - 1]?.cursor ?? 0) : before - 1
      const had = each.read.value
      each.read.value = had && from <= had.to + 1 && had.from <= to + 1 ? { from: Math.min(from, had.from), to: Math.max(to, had.to) } : { from, to }
    }
    for (const each of holds.values()) if (each.loaded.value) each.drawn.value = true
    heard()
  }
  /** Ask for something, and take it in unless the conversation was left meanwhile. */
  async function reading<T>(asked: Promise<T>, take: (answer: T, began: number) => void) {
    const began = ++beat
    const answer = await asked
    if (!closed) take(answer, began)
  }

  // Words come faster than the screen is drawn: they are gathered until it is.
  let timer: ReturnType<typeof setTimeout> | null = null
  const DRAW_MS = 40
  function flush() {
    timer = null
    const now = waiting
    waiting = []
    const byTurn = new Map<string, DeltaEvent[]>()
    for (const delta of now) {
      const key = delta.turn ?? `${BETWEEN}${delta.entry}`
      byTurn.set(key, [...(byTurn.get(key) ?? []), delta])
    }
    for (const [id, list] of byTurn) {
      const mine = hold(id)
      const drafts = new Map(mine.drafts.value.map((draft) => [draft.id, draft]))
      for (const delta of list) {
        const had = drafts.get(delta.entry)
        drafts.set(delta.entry, { id: delta.entry, type: delta.type, text: (had?.text ?? '') + delta.text, at: had?.at ?? Date.now() / 1000 })
      }
      mine.drafts.value = [...drafts.values()]
    }
  }
  function add(delta: DeltaEvent) {
    waiting.push(delta)
    timer ??= setTimeout(flush, DRAW_MS)
  }

  function putOutline(list: readonly TurnOutline[]) {
    for (const each of list) {
      const mine = hold(each.turn)
      if (JSON.stringify(mine.outline.value) === JSON.stringify(each)) continue
      mine.outline.value = each
      mine.failed.value = false
    }
  }
  /** The table of contents and the page at the end. What changed before that page is read when it comes near the screen. */
  function readEnd() {
    const upTo = listed()
    return reading(Promise.all([getOutline(session), getJournal(session)]), ([outline, page], began) => {
      // One that was asked for later is there already.
      if (began < endAt) return
      endAt = began
      if (began > holeAt) holeAt = 0
      putOutline(outline.turns)
      putPage(page, began)
      // What the list came to know meanwhile may not be in this page: only what it said before counts, and what was pushed.
      reached.value = Math.max(reached.value, upTo)
      reach(0)
    })
  }
  function reach(cursor: number) {
    told = Math.max(told, cursor)
    // Nothing was read yet, or something may be missing: it counts once the end was read.
    if (endAt && !holeAt) reached.value = Math.max(reached.value, told)
  }
  const miss = () => { holeAt = ++beat }
  async function load() {
    failed.value = null
    try {
      await readEnd()
      if (!closed) ready.value = true
    } catch (failure) {
      if (!closed) failed.value = failure
    }
  }
  async function refresh() {
    if (!ready.value) return load()
    miss()
    await readEnd()
  }
  async function ensure(turn: string) {
    const mine = holds.get(turn)
    const outline = mine?.outline.value
    if (!mine || !outline || mine.loaded.value || loading.has(turn)) return
    loading.add(turn)
    mine.failed.value = false
    try {
      // To its beginning, however long it is.
      let before: number | null = outline.last + 1
      while (before !== null && before > outline.first && !mine.loaded.value) {
        const asked: number = before
        let next: number | null = null
        await reading(getJournal(session, asked), (page, began) => {
          putPage(page, began, asked)
          next = page.before
        })
        if (closed) return
        before = next !== null && next < asked ? next : null
      }
      mine.checked.value = outline
      mine.drawn.value = true
    } catch {
      mine.failed.value = true
    } finally {
      loading.delete(turn)
    }
    // More of it became known on the way.
    if (!closed && !mine.failed.value && !mine.loaded.value) await ensure(turn)
  }
  const last = () => {
    let most = 0
    for (const each of holds.values()) most = Math.max(most, each.entries.value[each.entries.value.length - 1]?.cursor ?? 0, each.outline.value?.last ?? 0)
    return most
  }
  const said = () => [...holds.values()].flatMap((each) => each.entries.value.filter((entry): entry is BriefEntry => entry.type === 'brief' && entry.from === 'user')).sort((a, b) => a.cursor - b.cursor)
  return {
    session, turns, ready, failed, load, refresh, ensure, put, add, last, said, since: () => tail, reached, reach, miss,
    close: () => {
      closed = true
      if (timer) clearTimeout(timer)
    },
  }
}
export const isBetween = (turn: string) => turn.startsWith(BETWEEN)
