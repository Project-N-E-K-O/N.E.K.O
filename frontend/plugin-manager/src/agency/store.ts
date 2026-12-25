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
import type { AskEvent, BriefEntry, KindAbilities, SessionRow } from './journal/types'
import { useOutsideStore } from './outside/store'
import { HOLD_MS } from './sessions/groups'
import { askEphemeralCommission, consoleErrorCode, getCommissionDetail, getCommissionEvents, redirectCommission, takeBackCommission, tellCommission } from '@/api/console'

const POLL_MS = 3000
const DRAFTS_KEY = 'neko-agency-drafts'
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
/** What the built-in runtime can do, until the host says so itself. */
const HOUSE: KindAbilities = {
  owns_transcript: false, per_session_model: true, native_tools: false, counts_requests: true, redirect: true, ephemeral_ask: true,
  steer_mid_turn: true, host_compacts: true, images: true, resume: true, usage: 'full', asks_before: 'every_tool', model_route: 'host',
}

/** Something to do that another is to take over; `kind`: what the one before was. `spent`: the sign-in it used up, until `at` where that is known, as was found out at `since`. */
export interface Handing { session: string; kind: string; text: string; workdir: string; spent: { id: string; at: number | null; since: number } | null }
export type Say = 'tell' | 'redirect' | 'aside'
/**
 * Something the user said that is not among the entries yet. `back`: they took it back while nobody could tell whether the host
 * has it. It is not shown any more; where it turns out that it has, that is stopped. `commission`: what was made of it.
 */
export interface Sent { id: number; session: string; text: string; how: Say | 'start'; state: 'going' | 'there' | 'failed' | 'back'; at: number; after: number; commission?: string; run?: number | null; failure?: unknown }
/** The host said no: none of it is under way. Anything else that goes wrong may have gone wrong on the way back. */
const refused = (failure: unknown) => {
  const status = (failure as { response?: { status?: number } } | undefined)?.response?.status ?? 0
  return status >= 400 && status < 500
}
/** How the host says a commission stands, with why it could not be stopped. */
const standsAs = (failure: unknown) => (failure as { response?: { data?: { detail?: { status?: string } } } } | undefined)?.response?.data?.detail?.status
/** Something to do of which it is not known whether the host has it. */
const isOpen = (each: Sent) => each.state !== 'failed' || (each.how === 'start' && !refused(each.failure))
/** A question asked beside the work: it and its answer are not kept. */
export interface Aside { id: number; session: string; question: string; answer: string; state: 'asking' | 'answered' | 'failed'; failure?: unknown }

export const useAgencyStore = defineStore('agency', () => {
  const rows = shallowReactive(new Map<string, SessionRow>())
  const loaded = ref(false)
  const failure = shallowRef<unknown>(null)
  const outside = useOutsideStore()
  const live = ref(false)
  const abilities = shallowReactive(new Map<string, KindAbilities>())
  /** Kinds in which the user has more than one sign-in: only there is it said with which one a familiar works. */
  const several = shallowReactive(new Set<string>())
  /** Something to do that another familiar is to take over, on its way to the page where that one is summoned. It stays in this window. */
  const handing = shallowRef<Handing | null>(null)
  /** The sessions whose work is being given to another just now: once is enough, whichever page began it. */
  const handingOver = shallowReactive(new Set<string>())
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
  /** Something the user took back that could not be stopped: whoever shows what is in hand says so. */
  const unstopped = shallowRef<{ commission: string; run: number | null; failure: unknown } | null>(null)
  /** The sessions in which something that waits for its turn is being taken back just now. */
  const taking = shallowReactive(new Set<string>())
  /** What became of a question, as it was pushed: the last one of each session. */
  const settled = shallowReactive(new Map<string, AskEvent>())

  /** Without those that were just put away: such a row comes once more, saying so, and is as new as that. */
  const sessions = computed(() => [...rows.values()].filter((row) => !row.archived))
  /** Those put away: not kept up to date, read when they are looked at. */
  const archived = ref<SessionRow[]>([])
  const shelfFailure = shallowRef<unknown>(null)
  const rowOf = (id: string) => rows.get(id) ?? archived.value.find((row) => row.id === id) ?? null
  /** Null: not known. Then nothing is offered that it may not be able to do, and nothing is said of it. */
  const abilitiesOf = (kind: string) => abilities.get(kind) ?? (kind === 'builtin' ? HOUSE : null)

  function release(id: string) {
    const timer = holding.get(id)
    if (timer) clearTimeout(timer)
    holding.delete(id)
    held.delete(id)
  }
  /** To its last page: every project has its familiars. `upTo`: how new it is. `still`: nothing happened meanwhile, so that nobody moved from one page to another. */
  async function readSessions(params: { archived?: boolean }) {
    const read = new Map<string, SessionRow>()
    let upTo = 0
    let before: number | undefined
    for (;;) {
      const answer = await getSessions(before === undefined ? params : { ...params, before })
      if (before === undefined) upTo = answer.cursor
      for (const row of answer.sessions) read.set(row.id, row)
      if (answer.next === null || (before !== undefined && answer.next >= before)) return { read, upTo, still: answer.cursor === upTo }
      before = answer.next
    }
  }
  /** The one way in for a row, pushed or read: it never takes the place of a newer one, and what was read here stays read. */
  function putRow(row: SessionRow) {
    const before = rows.get(row.id)
    if (before && before.rev > row.rev) return
    if (before?.state === 'waiting_user' && row.state === 'working') {
      held.add(row.id)
      const timer = holding.get(row.id)
      if (timer) clearTimeout(timer)
      holding.set(row.id, setTimeout(() => release(row.id), HOLD_MS))
    } else if (held.has(row.id) && row.state !== 'working') release(row.id)
    const read = Math.max(before?.read_cursor ?? 0, row.read_cursor)
    rows.set(row.id, read >= row.cursor ? { ...row, read_cursor: read, unread: false, last_failed: false } : { ...row, read_cursor: read })
  }
  /** As of when it is known who is here: the last list, or the end of a session that was pushed since. The first connection goes on from there. */
  let listedTo = 0
  async function takeSessions(): Promise<boolean> {
    try {
      const { read, upTo, still } = await readSessions({})
      // Made before that, it would bring back who is gone since. It is asked for anew: something else in it may be new.
      if (upTo < listedTo) return false
      listedTo = upTo
      // Not in the list: gone, unless it came after the list was made. Or it moved meanwhile: then the next reading tells.
      const absent = [...rows.values()].filter((row) => !read.has(row.id) && row.rev <= upTo)
      if (still) for (const row of absent) rows.delete(row.id)
      for (const row of read.values()) putRow(row)
      failure.value = null
      return still || absent.every((row) => row.archived)
    } catch (reason) {
      failure.value = reason
      return false
    } finally {
      loaded.value = true
    }
  }
  /** Whoever asks for the list: where that does not settle who is here, it is read once more in a while. */
  async function loadSessions(): Promise<boolean> {
    const settled = await takeSessions()
    if (!settled) poll()
    return settled
  }
  async function loadArchived() {
    try {
      archived.value = [...(await readSessions({ archived: true })).read.values()]
      shelfFailure.value = null
    } catch (reason) {
      shelfFailure.value = reason
    }
  }
  let kindsAsked = 0
  let kindsTaken = 0
  async function loadKinds(): Promise<boolean> {
    const mine = ++kindsAsked
    try {
      const { runtimes } = await getKinds()
      // One that was asked for later is here already. (One that is not may never come: until then this is the best there is.)
      if (mine < kindsTaken) return true
      kindsTaken = mine
      for (const kind of runtimes) {
        abilities.set(kind.name, kind.capabilities)
        if ((kind.accounts?.count ?? 0) > 1) several.add(kind.name)
        else several.delete(kind.name)
      }
      return true
    } catch {
      return false
    }
  }

  // -- the connection ---------------------------------------------------------------------------
  let started = false
  let line: Line | null = null
  let patience: ReturnType<typeof setTimeout> | null = null
  let polling: ReturnType<typeof setTimeout> | null = null
  /** No connection for longer than a moment. */
  let lost = false
  /** What the host was told of whether this window is on the screen: then she leaves a question to the user, who reads it here. */
  let visible = false

  /**
   * Everything anew: after something was missed, while nothing is pushed, and until it could be read.
   * It may run beside what is pushed, and beside itself: each row and each entry says how new it is.
   */
  async function catchUp(polled = false) {
    // Those of other programs as well, where a page has them.
    if (polled) outside.poll(journal.value?.session ?? null)
    else outside.changed()
    const [list, entries, kinds] = await Promise.all([loadSessions(), journal.value?.load() ?? true, abilities.size ? true : loadKinds()])
    if (lost || !list || !entries || !kinds) poll()
  }
  /** Once more in a while. Nobody calls off what another asked for: one that went well may have been on its way before the other began. */
  function poll() {
    if (started) polling ??= setTimeout(() => {
      polling = null
      if (document.hidden) poll()
      else void catchUp(true)
    }, POLL_MS)
  }
  /** The connection there was before the last, for as long as that one does not stand: a word is told as it is said, and never again. */
  let before: Line | null = null
  function closeBefore() {
    before?.close()
    before = null
  }
  /** `on`: the same is listened to as before, and nothing of it is to be missed. */
  function connect(on = false) {
    const from = line?.last() || (listedTo ? String(listedTo) : '')
    if (!on) closeBefore()
    // One that does not stand yet has nothing that would be missed.
    if (on && !before) before = line
    else line?.close()
    visible = !document.hidden
    const mine: Line = openStream(journal.value?.session ?? null, {
      open: () => {
        // The one before may be taken up again meanwhile.
        if (line !== mine) return
        closeBefore()
        if (patience) clearTimeout(patience)
        patience = null
        live.value = true
        if (!lost) return
        lost = false
        void catchUp()
        // How many sign-ins there are may have changed meanwhile.
        void loadKinds()
      },
      lost: () => {
        // Every try that fails says so: asking for it instead has begun already.
        if (lost) return
        patience ??= setTimeout(() => {
          patience = null
          live.value = false
          lost = true
          void catchUp()
        }, PATIENCE_MS)
      },
      gap: () => void catchUp(),
      sessions: (event) => {
        for (const row of event.sessions) putRow(row)
        if (!event.gone?.length) return
        for (const id of event.gone) rows.delete(id)
        listedTo = Math.max(listedTo, Number(line?.last()) || 0)
      },
      item: ({ session, entry }) => {
        if (journal.value?.session === session) journal.value.put(entry)
      },
      delta: (event) => { if (journal.value?.session === event.session) journal.value.add(event) },
      outside: (event) => {
        if ('listed' in event) outside.changed()
        else void readOn(event.session)
      },
      removed: (event) => void readOn(event.session),
      ask: (event) => {
        if (event.state === 'open') settled.delete(event.session)
        else settled.set(event.session, event)
      },
    }, from, visible)
    line = mine
  }
  const looked = () => { if (line && journal.value && visible === document.hidden) connect(true) }

  /** Accounts are looked after in the console as well: back from there, it may be another number. */
  const back = () => void loadKinds()
  async function start() {
    if (started) return
    started = true
    window.addEventListener('focus', back)
    document.addEventListener('visibilitychange', looked)
    // The list first: the connection goes on from where it ends, and the journal is read after that. Nothing falls between.
    const [list, kinds] = await Promise.all([loadSessions(), loadKinds()])
    if (!started || line) return
    connect()
    const entries = await (journal.value?.load() ?? true)
    if (lost || !list || !entries || !kinds) poll()
  }
  function stop() {
    started = false
    window.removeEventListener('focus', back)
    document.removeEventListener('visibilitychange', looked)
    closeBefore()
    line?.close()
    line = null
    if (polling) clearTimeout(polling)
    polling = null
    if (patience) clearTimeout(patience)
    patience = null
    journal.value?.close()
    journal.value = null
    for (const id of [...held]) release(id)
  }
  /** How often what is shown was begun again, its own program having written it anew. */
  const again = ref(0)
  function begun(session: string): Journal {
    return openJournal(session, reconcile, () => {
      if (journal.value?.session !== session) return
      journal.value = begun(session)
      again.value += 1
      void readOn(session)
    })
  }
  /** There is more to read of a session, if it is the one that is shown. */
  async function readOn(session: string) {
    const at = journal.value
    if (at?.session === session && !(await at.load()) && journal.value === at) poll()
  }
  /** Show one session (null: none), and listen to what happens in it. */
  function show(session: string | null) {
    if ((journal.value?.session ?? null) === session) return
    journal.value?.close()
    aside.value = null
    journal.value = session ? begun(session) : null
    // Before there is a connection, `start` does it.
    if (!line) return
    connect()
    const mine = journal.value
    void mine?.load().then((read) => { if (!read && journal.value === mine) poll() })
  }

  // -- what the user does -----------------------------------------------------------------------
  let count = 0
  /** What the user said is written down now, however that came to be known: the copy shown meanwhile goes. */
  function reconcile() {
    const at = journal.value
    const open = sent.value.filter((each) => each.session === at?.session && isOpen(each))
    if (!at || !open.length) return
    const said = at.said()
    const known = new Set<number>()
    for (const mine of open) {
      const same = (each: { text: string }) => each.text.trim() === mine.text.trim()
      // Said again in the same words since, what turns up is that: this went nowhere, or its own reply still tells what it became.
      if ((mine.state === 'back' || mine.state === 'failed') && open.some((other) => other.id > mine.id && same(other))) continue
      const found = said.find((brief) => same(brief) && (mine.commission ? brief.commission === mine.commission : brief.cursor > mine.after))
      if (found) {
        known.add(mine.id)
        if (mine.state === 'back' && found.commission) void callOff(mine.session, found.commission)
        // Said twice in the same words: each has an entry of its own.
        for (const other of open) if (other !== mine && same(other)) other.after = Math.max(other.after, found.cursor)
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
        // The host says "success" also where nothing came of it in time.
        const words = (answer.answer || answer.text || '').trim()
        const failed = answer.success === false || Boolean(answer.error) || Boolean(answer.cancelled) || !words
        if (shown) Object.assign(shown, { answer: words, state: failed ? 'failed' : 'answered' })
      } catch (reason) {
        const shown = now()
        if (shown) Object.assign(shown, { state: 'failed', failure: reason })
      }
      return
    }
    // Of what was taken back and never heard of again, in the same words: taken for this, this would be stopped. In other words
    // it is still to be stopped, should it turn up.
    sent.value = sent.value.filter((each) => each.state !== 'back' || each.session !== session || !each.failure || each.text.trim() !== text.trim())
    // The journal may not be read yet: then the list knows how far the session has come.
    const mine: Sent = { id: ++count, session, text, how, state: 'going', at: Date.now() / 1000, after: Math.max(journal.value?.last.value ?? 0, row?.cursor ?? 0) }
    sent.value.push(mine)
    const now = () => sent.value.find((each) => each.id === mine.id)
    try {
      if (how === 'start') {
        const { commission_id: made, run } = await startCommission(session, text)
        const shown = now()
        if (shown?.state === 'back') {
          forget(mine.id)
          void callOff(session, made, run)
        } else if (shown) Object.assign(shown, { commission: made, run })
      } else if (!commission) throw new Error('nothing in hand')
      else if (how === 'redirect') await redirectCommission(commission, text)
      // From the input, which gives way to a question: none was seen.
      else await tellCommission(commission, text, { question_id: null })
      const shown = now()
      if (shown) shown.state = 'there'
      reconcile()
      if (!live.value) void catchUp()
    } catch (reason) {
      const shown = now()
      if (shown?.state === 'back') {
        if (refused(reason)) forget(mine.id)
        else shown.failure = reason
      } else if (shown) Object.assign(shown, { state: 'failed', failure: reason })
      // Written down already, it was let go of here. The host says itself that it went nowhere all the same, and why.
      else if (mine.state !== 'back' && refused(reason)) sent.value.push({ ...mine, state: 'failed', failure: reason })
    }
  }
  /**
   * Back into the input, where the user sees to whom it goes now: something else may be in hand than when it was said. Nobody is
   * to go on with it: what the host made of it is stopped, as soon as it is known that it made anything of it.
   */
  function takeBack(id: number) {
    const mine = sent.value.find((each) => each.id === id)
    if (!mine) return
    draft(mine.session, mine.text)
    const { commission, run } = mine
    if (mine.how === 'start' && isOpen(mine) && !commission) mine.state = 'back'
    else forget(id)
    if (commission) void callOff(mine.session, commission, run)
  }
  const draft = (session: string, text: string) => { drafts[session] = [drafts[session], text].filter(Boolean).join('\n') }
  /**
   * The same of what waits for its turn. All that was said to the commission where it is what that was given: it is stopped then,
   * and nobody hears the rest either. Fails where its familiar may have it by now: then it stays where it is.
   * Once at a time in a session, whichever page of it began it, and until it is read what became of it: what stands there still
   * could be taken back twice, and would be in the input twice.
   */
  async function takeBackWaiting(session: string, entry: BriefEntry) {
    if (taking.has(session)) return
    taking.add(session)
    try {
      await takeOut(session, entry)
    } finally {
      void readOn(session).finally(() => taking.delete(session))
    }
  }
  async function takeOut(session: string, entry: BriefEntry) {
    const commission = entry.commission
    if (!commission) return
    const words = entry.given ? journal.value?.said().filter((each) => each.commission === commission && each.turn === null) ?? [entry] : [entry]
    const held = rows.get(session)?.commission
    const back = () => draft(session, words.map((each) => each.text).join('\n'))
    try {
      const { stopped } = await takeBackCommission(commission, entry.given ? { run: held?.id === commission ? held.run : null } : { entry: entry.id })
      // Over before that came, it was done: there is nothing to say again.
      if (stopped !== false) back()
    } catch (failure) {
      const code = consoleErrorCode(failure)
      if (code === 'stop_unclosed') {
        // Down as stopped, though something of it is still to be closed: nobody goes on with it. Where not even that was written, it goes on.
        if (standsAs(failure) === 'cancelled') back()
        throw failure
      }
      const lost = !refused(failure)
      // That there is nothing to take back is said as well where that was done before, and the answer to that was lost.
      if (!lost && code !== 'begun' && code !== 'no_commission') throw failure
      const gone = await isTakenBack(commission, entry)
      // (What is shown may be of before: it would go with the next reading, and be nowhere.)
      if (gone === null) await readOn(session)
      // Where nobody can say, what stands here still can be taken back once more; given back as well, there would be one more of it each
      // time. What does not is not to be lost, and that it may go on is said.
      const stands = journal.value?.session === session && journal.value.said().some((each) => each.id === entry.id)
      if (gone || (gone === null && lost && !stands)) back()
      if (!gone) throw failure
    }
  }
  /**
   * Whether nobody goes on with what was to be taken back, by what is on record of its commission. What is shown does not tell:
   * a commission goes from one session to another, and no two things are read at the same moment. Null: that cannot be told.
   */
  async function isTakenBack(commission: string, entry: BriefEntry): Promise<boolean | null> {
    try {
      const { status } = await getCommissionDetail(commission)
      // What it was given is taken back by stopping it, and of one that is stopped nobody hears a word.
      if (status === 'cancelled' || entry.given) return status === 'cancelled'
      const seq = Number(entry.id.slice(entry.id.lastIndexOf(':') + 1))
      // The row of a word that was taken back is not among them any more.
      const { items } = await getCommissionEvents(commission, { after: seq - 1, limit: 1 })
      return items[0]?.seq !== seq
    } catch (failure) {
      return consoleErrorCode(failure) === 'no_commission' ? true : null
    }
  }
  /** `run`: the one that began with what is taken back, where its reply told. Gone on with elsewhere since, it is another one. */
  async function callOff(session: string, commission: string, run?: number | null) {
    const held = () => rows.get(session)?.commission
    let of = run ?? null
    try {
      // Else the list says which run of it that is, and may not have it yet.
      if (of === null && held()?.id !== commission) await loadSessions()
      if (of === null && held()?.id === commission) of = held()?.run ?? null
      await takeBackCommission(commission, { run: of })
      if (!live.value) void catchUp()
    } catch (failure) {
      // Over, and taken up again since: that was somebody else.
      if (consoleErrorCode(failure) !== 'not_taken') unstopped.value = { commission, run: of, failure }
    }
  }
  const forget = (id: number) => { sent.value = sent.value.filter((each) => each.id !== id) }

  // While something is written it is read to its end many times a second: told once in a while.
  const TELL_MS = 1200
  const telling = new Map<string, ReturnType<typeof setTimeout>>()
  /** The user saw everything up to there. At once here; where the host cannot be written to, here is where it stays. */
  function seen(session: string, cursor: number) {
    const row = rows.get(session)
    if (!row || cursor <= row.read_cursor) return
    putRow({ ...row, read_cursor: cursor })
    if (telling.has(session)) return
    telling.set(session, setTimeout(() => {
      telling.delete(session)
      void markRead(session, rows.get(session)?.read_cursor ?? cursor).catch(() => {})
    }, TELL_MS))
  }

  return {
    rows, sessions, archived, rowOf, loadArchived, loaded, failure, shelfFailure, live, journal, held, drafts, sent, aside, unstopped, taking, settled, abilitiesOf, several, handing, handingOver,
    again, readOn, start, stop, show, loadSessions, loadKinds, say, takeBack, takeBackWaiting, forget, seen,
  }
})
