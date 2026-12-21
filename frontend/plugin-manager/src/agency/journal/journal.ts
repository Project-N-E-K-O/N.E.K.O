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
import type { DeltaEvent, JournalEntry, JournalPage, TurnOutline } from './types'

export interface TurnHold {
  id: string
  outline: ShallowRef<TurnOutline | null>
  entries: ShallowRef<JournalEntry[]>
  drafts: ShallowRef<Draft[]>
  /** Everything it holds has been read. */
  loaded: Ref<boolean>
  failed: Ref<boolean>
  view: ComputedRef<TurnView>
  first: () => number
}
/** What stands between two turns, a line of its own in the list. */
const BETWEEN = 'between:'
const PAGES_AT_ONCE = 12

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
  close: () => void
}

export function openJournal(session: string): Journal {
  const holds = shallowReactive(new Map<string, TurnHold>())
  const ready = ref(false)
  const failed = shallowRef<unknown>(null)
  const loading = new Set<string>()
  let waiting: DeltaEvent[] = []
  let closed = false

  function hold(id: string): TurnHold {
    const had = holds.get(id)
    if (had) return had
    const outline = shallowRef<TurnOutline | null>(null)
    const entries = shallowRef<JournalEntry[]>([])
    const drafts = shallowRef<Draft[]>([])
    // One that is not in the table of contents began while the page looks on: nothing of it is missing.
    const loaded = ref(true)
    const made: TurnHold = {
      id, outline, entries, drafts, loaded, failed: ref(false),
      view: computed(() => turnView(id, entries.value, drafts.value, outline.value, loaded.value)),
      first: () => outline.value?.first ?? entries.value[0]?.cursor ?? Number.MAX_SAFE_INTEGER,
    }
    holds.set(id, made)
    return made
  }
  const turns = computed(() => [...holds.values()].sort((a, b) => a.first() - b.first()))
  const homeOf = (entry: JournalEntry) => (entry.type === 'turn' ? entry.id : entry.turn ?? `${BETWEEN}${entry.id}`)

  function put(entry: JournalEntry) {
    const mine = hold(homeOf(entry))
    const list = mine.entries.value
    const at = list.findIndex((each) => each.id === entry.id)
    if (at >= 0) mine.entries.value = list.map((each, index) => (index === at ? entry : each))
    else {
      let place = list.length
      while (place > 0 && list[place - 1]!.cursor > entry.cursor) place -= 1
      mine.entries.value = [...list.slice(0, place), entry, ...list.slice(place)]
    }
    // The entry has everything that was pushed before it: what was gathered of it goes, on the screen and off it.
    if (mine.drafts.value.some((draft) => draft.id === entry.id)) mine.drafts.value = mine.drafts.value.filter((draft) => draft.id !== entry.id)
    if (waiting.length) waiting = waiting.filter((delta) => delta.entry !== entry.id)
    // A turn that is over has nothing left that is being written.
    if (entry.type === 'turn' && entry.ended_at !== null) mine.drafts.value = []
  }
  /** `to`: the page was read from here back; what follows is not in it. */
  function putPage(page: JournalPage, to = Number.MAX_SAFE_INTEGER) {
    for (const entry of page.entries) put(entry)
    const from = page.before === null ? 0 : page.entries[0]?.cursor ?? Number.MAX_SAFE_INTEGER
    for (const each of holds.values()) {
      const outline = each.outline.value
      if (outline && outline.first >= from && outline.last < to) each.loaded.value = true
    }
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
      const known = holds.has(each.turn)
      const mine = hold(each.turn)
      mine.outline.value = each
      if (!known) mine.loaded.value = false
    }
  }
  async function load() {
    failed.value = null
    try {
      const [outline, page] = await Promise.all([getOutline(session), getJournal(session)])
      if (closed) return
      putOutline(outline.turns)
      putPage(page)
      ready.value = true
    } catch (failure) {
      if (!closed) failed.value = failure
    }
  }
  async function refresh() {
    if (!ready.value) return load()
    const [outline, page] = await Promise.all([getOutline(session), getJournal(session)])
    if (closed) return
    putOutline(outline.turns)
    putPage(page)
    // More happened than one page holds: what lies between is read when it comes near the screen.
    const from = page.entries[0]?.cursor ?? 0
    if (page.before !== null) for (const each of holds.values()) if (each.outline.value && each.outline.value.first < from && each.outline.value.last >= from) each.loaded.value = false
  }
  async function ensure(turn: string) {
    const mine = holds.get(turn)
    const outline = mine?.outline.value
    if (!mine || !outline || mine.loaded.value || loading.has(turn)) return
    loading.add(turn)
    mine.failed.value = false
    try {
      let before: number | null = outline.last + 1
      for (let page = 0; page < PAGES_AT_ONCE && before !== null && before > outline.first; page += 1) {
        const read: JournalPage = await getJournal(session, before)
        if (closed) return
        putPage(read, before)
        if (mine.loaded.value) break
        before = read.before
      }
      mine.loaded.value = true
    } catch {
      mine.failed.value = true
    } finally {
      loading.delete(turn)
    }
  }
  const last = () => {
    let most = 0
    for (const each of holds.values()) most = Math.max(most, each.entries.value[each.entries.value.length - 1]?.cursor ?? 0, each.outline.value?.last ?? 0)
    return most
  }
  return {
    session, turns, ready, failed, load, refresh, ensure, put, add, last,
    close: () => {
      closed = true
      if (timer) clearTimeout(timer)
    },
  }
}
export const isBetween = (turn: string) => turn.startsWith(BETWEEN)
