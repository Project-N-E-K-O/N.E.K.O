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
import type { BriefEntry, DeltaEvent, JournalEntry, JournalOutline, JournalPage, TurnOutline } from './types'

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
  /** Read the table of contents and what is at the end: at first, after something was missed, while nothing is pushed. Whether that worked. */
  load: () => Promise<boolean>
  /** Something may have been missed, nobody knows what: nothing that was read before is taken for certain any more. */
  missed: () => void
  ensure: (turn: string) => Promise<void>
  put: (entry: JournalEntry) => void
  add: (delta: DeltaEvent) => void
  /** The latest row that anything here has in it. */
  last: ComputedRef<number>
  /** What the user said, of what was read so far. */
  said: () => BriefEntry[]
  /** From where on everything is here: what is older has been on record for long. */
  since: () => number
  close: () => void
}

const newest = (entries: readonly JournalEntry[]) => entries.reduce((most, entry) => Math.max(most, entry.rev), 0)
/** How much there is of the text that comes in pieces: of a preview, of what it is a preview of. A step that is over has all of it, also where that is less than was written on the way. */
function lengthOf(entry: JournalEntry): number {
  if ((entry.type === 'tool' || entry.type === 'thinking') && entry.ended_at !== null) return Infinity
  if (entry.type === 'tool') return entry.result_full?.size ?? entry.result.length
  if (entry.type === 'thinking') return entry.full?.size ?? entry.text.length
  return entry.type === 'reply' ? entry.text.length : 0
}

/**
 * Answers and what is pushed come in any order. Nothing here keeps count of which was first: every entry and
 * every line of the table of contents says how new it is (`rev`), every piece of a text where it belongs
 * (`offset`), and there is one way in for each (`place`, `putOutline`, `flush`).
 *
 * `heard`: something was read, or the user's own words came in.
 */
export function openJournal(session: string, heard: () => void = () => {}): Journal {
  const holds = shallowReactive(new Map<string, Held>())
  const ready = ref(false)
  const failed = shallowRef<unknown>(null)
  const loading = new Set<string>()
  let waiting: DeltaEvent[] = []
  let closed = false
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
      id, outline, entries, drafts, loaded, checked, drawn, failed: ref(false),
      view: computed(() => turnView(id, entries.value, drafts.value, outline.value, drawn.value || loaded.value)),
      first: () => outline.value?.first ?? entries.value[0]?.cursor ?? Number.MAX_SAFE_INTEGER,
    }
    holds.set(id, made)
    return made
  }
  const turns = computed(() => [...holds.values()].sort((a, b) => a.first() - b.first()))
  const homeOf = (entry: JournalEntry) => (entry.type === 'turn' ? entry.id : entry.turn ?? `${BETWEEN}${entry.id}`)

  /** The one way in for an entry, pushed or read: it never takes the place of a newer state of itself. */
  function place(entry: JournalEntry) {
    // What came in pieces before it is put where it belongs first.
    if (waiting.length) flush()
    const mine = hold(homeOf(entry))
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
    hold(homeOf(entry), true)
    place(entry)
    if (entry.type === 'brief' && entry.from === 'user') heard()
  }
  /** `before`: the page was read from there back; without, it is the one at the end. */
  function putPage(page: JournalPage, before?: number) {
    for (const entry of page.entries) place(entry)
    cover(page.before === null ? 0 : page.entries[0]?.cursor ?? Number.MAX_SAFE_INTEGER, before === undefined ? page.entries[page.entries.length - 1]?.cursor ?? 0 : before - 1)
    for (const each of holds.values()) if (each.loaded.value) each.drawn.value = true
    heard()
  }
  function putOutline(answer: JournalOutline) {
    for (const each of answer.turns) {
      const mine = hold(each.turn)
      if (mine.outline.value && mine.outline.value.rev >= each.rev) continue
      mine.outline.value = each
      mine.failed.value = false
    }
    for (const entry of answer.between) place(entry)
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
      const key = delta.turn ?? `${BETWEEN}${delta.entry}`
      byTurn.set(key, [...(byTurn.get(key) ?? []), delta])
    }
    for (const [id, list] of byTurn) {
      const mine = hold(id, true)
      // Over, by the newer of the two that say so, nothing is written in it any more: this was on its way still.
      const head = mine.entries.value.find((each) => each.type === 'turn')
      const told = mine.outline.value
      if ((head && head.rev >= (told?.rev ?? 0) ? head : told)?.ended_at) continue
      const drafts = [...mine.drafts.value]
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

  function missed() {
    read.value = []
    for (const each of holds.values()) {
      each.checked.value = null
      each.failed.value = false
    }
  }
  async function load(): Promise<boolean> {
    try {
      const [outline, page] = await Promise.all([getOutline(session), getJournal(session)])
      if (closed) return true
      putOutline(outline)
      // What changed before this page is read when it comes near the screen.
      putPage(page)
      ready.value = true
      failed.value = null
      return true
    } catch (failure) {
      if (!closed && !ready.value) failed.value = failure
      return false
    }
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
        const page: JournalPage = await getJournal(session, before)
        if (closed) return
        putPage(page, before)
        before = page.before !== null && page.before < before ? page.before : null
      }
      if (!mine.loaded.value) mine.checked.value = outline
      mine.drawn.value = true
    } catch {
      mine.failed.value = true
    } finally {
      loading.delete(turn)
    }
    // More of it became known on the way.
    if (!closed && !mine.failed.value && !mine.loaded.value) await ensure(turn)
  }
  return {
    session, turns, ready, failed, load, missed, ensure, put, add,
    last: computed(() => [...holds.values()].reduce((most, each) => Math.max(most, each.outline.value?.rev ?? 0, newest(each.entries.value)), 0)),
    said: () => turns.value.flatMap((each) => each.entries.value.filter((entry): entry is BriefEntry => entry.type === 'brief' && entry.from === 'user')),
    since: () => read.value[read.value.length - 1]?.from ?? 0,
    close: () => {
      closed = true
      if (timer) clearTimeout(timer)
    },
  }
}
export const isBetween = (turn: string) => turn.startsWith(BETWEEN)
