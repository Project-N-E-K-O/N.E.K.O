/**
 * What the agency's window holds: the familiars' sessions, what each kind can do, the journal of
 * the one that is shown, and the one connection all of it is kept up to date by.
 *
 * While the connection does not stand, the same is asked for every few seconds instead.
 */
import { computed, reactive, ref, shallowReactive, shallowRef, watch } from 'vue'
import { defineStore } from 'pinia'
import { getKinds, getSessions, markRead, openStream, startCommission } from './journal/client'
import type { Line } from './journal/client'
import { openJournal } from './journal/journal'
import type { Journal } from './journal/journal'
import type { AskEvent, KindAbilities, SessionRow } from './journal/types'
import { HOLD_MS } from './sessions/groups'
import { askEphemeralCommission, redirectCommission, tellCommission } from '@/api/console'

const POLL_MS = 3000
const DRAFTS_KEY = 'neko-agency-drafts'
/** No answer came, or none from the host itself: whether it was done is not known. */
function unanswered(failure: unknown): boolean {
  const status = (failure as { response?: { status?: number } } | null)?.response?.status
  return status === undefined || (status >= 500 && status !== 501)
}
function draftsKept(): Record<string, string> {
  try {
    const kept: unknown = JSON.parse(sessionStorage.getItem(DRAFTS_KEY) ?? '{}')
    return Object.fromEntries(Object.entries(kept ?? {}).filter((each): each is [string, string] => typeof each[1] === 'string'))
  } catch {
    return {}
  }
}
/** A connection that comes back within this long was never missed. */
const PATIENCE_MS = 2500
/** What the built-in runtime can do: taken for a kind until its own is known. */
const HOUSE: KindAbilities = {
  owns_transcript: false, per_session_model: true, native_tools: false, counts_requests: true, redirect: true, ephemeral_ask: true,
  steer_mid_turn: true, host_compacts: true, images: true, resume: true, usage: 'full', asks_before: 'every_tool', model_route: 'host',
}

export type Say = 'tell' | 'redirect' | 'aside'
/** Something the user said that is not among the entries yet. `unsure`: no answer came, so it may have been taken all the same. */
export interface Sent {
  id: number; session: string; text: string; how: Say | 'start'
  /** Whom it was meant for: what was in hand then. */
  commission: string | null
  state: 'going' | 'there' | 'failed'; after: number; failure?: unknown; unsure?: boolean
}
/** A question asked beside the work: it and its answer are not kept. */
export interface Aside { id: number; session: string; question: string; answer: string; state: 'asking' | 'answered' | 'failed'; failure?: unknown }

export const useAgencyStore = defineStore('agency', () => {
  const rows = shallowReactive(new Map<string, SessionRow>())
  const loaded = ref(false)
  const failure = shallowRef<unknown>(null)
  const live = ref(false)
  const abilities = shallowReactive(new Map<string, KindAbilities>())
  const journal = shallowRef<Journal | null>(null)
  /** Those answered a moment ago, kept among the waiting for that moment. */
  const held = shallowReactive(new Set<string>())
  const holding = new Map<string, ReturnType<typeof setTimeout>>()
  /** What was typed for each and not sent. Kept by the window, which may be sent to another familiar's address from outside. */
  const drafts = reactive(draftsKept())
  watch(drafts, () => {
    try {
      sessionStorage.setItem(DRAFTS_KEY, JSON.stringify(Object.fromEntries(Object.entries(drafts).filter(([, text]) => text))))
    } catch {
      // Nowhere to keep them: they last as long as the page.
    }
  })
  const sent = ref<Sent[]>([])
  const aside = ref<Aside | null>(null)
  /** What became of a question, as it was pushed: the last one of each session. */
  const settled = shallowReactive(new Map<string, AskEvent>())

  const sessions = computed(() => [...rows.values()])
  /** Those put away: not kept up to date, read when they are looked at. */
  const archived = ref<SessionRow[]>([])
  const shelfFailure = shallowRef<unknown>(null)
  const rowOf = (id: string) => rows.get(id) ?? archived.value.find((row) => row.id === id) ?? null
  const abilitiesOf = (kind: string) => abilities.get(kind) ?? HOUSE

  function release(id: string) {
    const timer = holding.get(id)
    if (timer) clearTimeout(timer)
    holding.delete(id)
    held.delete(id)
  }
  // A list that is on its way may be older than what is pushed meanwhile, and than a list that was asked for later.
  let beat = 0
  const pushedAt = new Map<string, number>()
  let asked = 0
  let taken = 0
  /** The row up to which the first list goes: the connection goes on from there. */
  let heardTo = 0
  async function readSessions(params: { archived?: boolean }) {
    const read = new Map<string, SessionRow>()
    let before: number | undefined
    // The list is short; it is read to its end so that every project has its familiars.
    for (;;) {
      const answer = await getSessions(before === undefined ? params : { ...params, before })
      if (before === undefined && !params.archived) heardTo = Math.max(heardTo, ...answer.sessions.map((row) => row.cursor))
      for (const row of answer.sessions) read.set(row.id, row)
      if (answer.next === null || (before !== undefined && answer.next >= before)) return read
      before = answer.next
    }
  }
  function putRow(row: SessionRow) {
    const before = rows.get(row.id)
    if (before?.state === 'waiting_user' && row.state === 'working') {
      held.add(row.id)
      const timer = holding.get(row.id)
      if (timer) clearTimeout(timer)
      holding.set(row.id, setTimeout(() => release(row.id), HOLD_MS))
    } else if (held.has(row.id) && row.state !== 'working') release(row.id)
    // Read here a moment ago, and the host has not heard of it yet: not unread again meanwhile.
    const ahead = before && before.read_cursor > row.read_cursor && row.cursor <= before.read_cursor
    rows.set(row.id, ahead ? { ...row, read_cursor: before.read_cursor, unread: false, last_failed: false } : row)
  }
  async function loadSessions() {
    const began = beat
    const mine = ++asked
    try {
      const read = await readSessions({})
      if (mine < taken) return
      taken = mine
      const newer = (id: string) => (pushedAt.get(id) ?? 0) > began
      for (const id of [...rows.keys()]) if (!read.has(id) && !newer(id)) rows.delete(id)
      for (const row of read.values()) if (!newer(row.id)) putRow(row)
      failure.value = null
    } catch (reason) {
      if (mine > taken) {
        failure.value = reason
        retry()
      }
    } finally {
      loaded.value = true
    }
  }
  async function loadArchived() {
    try {
      archived.value = [...(await readSessions({ archived: true })).values()]
      shelfFailure.value = null
    } catch (reason) {
      shelfFailure.value = reason
      retry()
    }
  }
  async function loadKinds() {
    try {
      for (const kind of (await getKinds()).runtimes) abilities.set(kind.name, kind.capabilities)
    } catch {
      // A service from before there was a list of kinds: each is taken for what the built-in one can do.
    }
  }

  // -- the connection ---------------------------------------------------------------------------
  let started = false
  let line: Line | null = null
  let patience: ReturnType<typeof setTimeout> | null = null
  let polling: ReturnType<typeof setInterval> | null = null
  let missed = false

  let asking = false
  let once = false
  /** The list first, then the journal: it is known to hold what the list says of the session then. */
  async function catchUp() {
    journal.value?.miss()
    // What is on its way may have been made before this was missed: once more after it.
    once = true
    if (asking) return
    asking = true
    if (!abilities.size) void loadKinds()
    if (shelfFailure.value) void loadArchived()
    for (const session of owed) tell(session)
    while (once) {
      once = false
      await loadSessions()
      await journal.value?.refresh().catch(retry)
    }
    asking = false
  }
  function poll(on: boolean) {
    if (polling) clearInterval(polling)
    polling = on ? setInterval(() => { if (!document.hidden && !asking) void catchUp() }, POLL_MS) : null
  }
  let again: ReturnType<typeof setTimeout> | null = null
  /** What could not be read is asked for again in a while, also where the connection stands. Without one it is asked for anyway. */
  function retry() {
    if (!started || polling) return
    again ??= setTimeout(() => {
      again = null
      if (started && !polling) void catchUp()
    }, POLL_MS)
  }
  function connect() {
    line?.close()
    line = openStream(journal.value?.session ?? null, {
      open: () => {
        if (patience) clearTimeout(patience)
        patience = null
        poll(false)
        live.value = true
        if (missed) void catchUp()
        missed = false
      },
      lost: () => {
        // Every try that fails says so: asking for it instead has begun already.
        if (polling) return
        patience ??= setTimeout(() => {
          patience = null
          live.value = false
          missed = true
          poll(true)
        }, PATIENCE_MS)
      },
      gap: () => void catchUp(),
      sessions: (event) => {
        beat += 1
        for (const row of event.sessions) {
          pushedAt.set(row.id, beat)
          putRow(row)
          if (journal.value?.session === row.id) journal.value.reach(row.cursor)
        }
        for (const id of event.gone ?? []) { pushedAt.set(id, beat); rows.delete(id) }
      },
      item: ({ session, entry }) => {
        if (journal.value?.session === session) journal.value.put(entry)
      },
      delta: (event) => { if (journal.value?.session === event.session) journal.value.add(event) },
      ask: (event) => {
        if (event.state === 'open') settled.delete(event.session)
        else settled.set(event.session, event)
      },
    }, line?.last() || (heardTo ? String(heardTo) : ''))
  }

  async function start() {
    if (started) return
    started = true
    await Promise.all([loadSessions(), loadKinds()])
    if (!started || line) return
    connect()
    // Asked for beside the list, it may be older than what the connection goes on from.
    void journal.value?.refresh().catch(retry)
  }
  function stop() {
    started = false
    line?.close()
    line = null
    poll(false)
    if (patience) clearTimeout(patience)
    patience = null
    if (again) clearTimeout(again)
    again = null
    journal.value?.close()
    journal.value = null
    for (const id of [...held]) release(id)
  }
  /** Show one session (null: none), and listen to what happens in it. */
  function show(session: string | null) {
    if ((journal.value?.session ?? null) === session) return
    journal.value?.close()
    aside.value = null
    journal.value = session ? openJournal(session, { heard: reconcile, listed: () => rows.get(session)?.cursor ?? 0 }) : null
    if (started) connect()
    void journal.value?.load()
  }

  // -- what the user does -----------------------------------------------------------------------
  let count = 0
  /** What the user said is written down now, however that came to be known: the copy shown meanwhile goes. */
  function reconcile() {
    const at = journal.value
    const open = sent.value.filter((each) => each.session === at?.session && (each.state !== 'failed' || each.unsure))
    if (!at || !open.length) return
    const said = at.said()
    const known = new Set<number>()
    for (const mine of open) {
      const found = said.find((brief) => brief.cursor > mine.after && brief.text.trim() === mine.text.trim())
      if (found) {
        known.add(mine.id)
        // Said twice in the same words: each has an entry of its own.
        for (const other of open) if (other.id > mine.id && other.text.trim() === mine.text.trim()) other.after = Math.max(other.after, found.cursor)
        // Taken by the host, and more than a page has happened since: it stands further up.
      } else if (mine.state === 'there' && at.since() > mine.after) known.add(mine.id)
    }
    if (known.size) sent.value = sent.value.filter((each) => !known.has(each.id))
  }
  async function say(session: string, text: string, how: Say | 'start') {
    const row = rows.get(session)
    const commission = row?.commission?.id
    if (how === 'aside') {
      if (!commission) return
      const mine: Aside = { id: ++count, session, question: text, answer: '', state: 'asking' }
      aside.value = mine
      const now = () => (aside.value?.id === mine.id ? aside.value : null)
      try {
        const answer = await askEphemeralCommission(commission, text)
        const shown = now()
        if (shown) Object.assign(shown, { answer: answer.answer ?? answer.text ?? '', state: answer.success === false ? 'failed' : 'answered' })
      } catch (reason) {
        const shown = now()
        if (shown) Object.assign(shown, { state: 'failed', failure: reason })
      }
      return
    }
    // The journal may not be read yet: then the list knows how far the session has come.
    const mine: Sent = { id: ++count, session, text, how, commission: commission ?? null, state: 'going', after: Math.max(journal.value?.last() ?? 0, row?.cursor ?? 0) }
    sent.value.push(mine)
    const now = () => sent.value.find((each) => each.id === mine.id)
    try {
      if (how === 'start') await startCommission(session, text)
      else if (!commission) throw new Error('nothing in hand')
      else if (how === 'redirect') await redirectCommission(commission, text)
      else await tellCommission(commission, text)
      const shown = now()
      if (shown) shown.state = 'there'
      reconcile()
      if (!live.value) void catchUp()
    } catch (reason) {
      const shown = now()
      if (!shown) return
      const unsure = unanswered(reason)
      Object.assign(shown, { state: 'failed', failure: reason, unsure })
      // Perhaps only the answer was lost: then it is in the journal.
      if (unsure) void catchUp()
    }
  }
  /** Once more, to whom it was meant for. Something else in hand by now, that is the user's to say: the words go back to the input. */
  function sayAgain(id: number) {
    const mine = sent.value.find((each) => each.id === id)
    if (!mine) return
    forget(id)
    if (mine.how === 'start' || (mine.commission && mine.commission === rows.get(mine.session)?.commission?.id)) void say(mine.session, mine.text, mine.how)
    else drafts[mine.session] = [drafts[mine.session], mine.text].filter(Boolean).join('\n')
  }
  const forget = (id: number) => { sent.value = sent.value.filter((each) => each.id !== id) }

  // While something is written it is read to its end many times a second: told once in a while.
  const TELL_MS = 1200
  const telling = new Map<string, ReturnType<typeof setTimeout>>()
  /** The user saw it to its end. At once here; where the host cannot be written to, here is where it stays. */
  function seen(session: string, cursor: number) {
    const row = rows.get(session)
    // Not to its end yet: that something is new there stays as it is.
    const all = cursor >= (row?.cursor ?? 0)
    if (!row || (cursor <= row.read_cursor && !(all && (row.unread || row.last_failed)))) return
    rows.set(session, { ...row, read_cursor: Math.max(row.read_cursor, cursor), ...(all ? { unread: false, last_failed: false } : {}) })
    if (telling.has(session)) return
    telling.set(session, setTimeout(() => {
      telling.delete(session)
      tell(session)
    }, TELL_MS))
  }
  /** Those of which the host has not heard how far they were read. */
  const owed = new Set<string>()
  function tell(session: string) {
    const cursor = rows.get(session)?.read_cursor
    owed.delete(session)
    if (cursor === undefined) return
    void markRead(session, cursor).catch((reason: unknown) => {
      // A host that takes nothing from here (it is not on this machine) will not take it later either.
      if (!unanswered(reason)) return
      owed.add(session)
      retry()
    })
  }

  return {
    rows, sessions, archived, rowOf, loadArchived, loaded, failure, shelfFailure, live, journal, held, drafts, sent, aside, settled, abilitiesOf,
    start, stop, show, loadSessions, say, sayAgain, forget, seen,
  }
})
