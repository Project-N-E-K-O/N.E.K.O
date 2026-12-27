/**
 * What the agency's window holds: the familiars' sessions, what each kind can do, the journal of
 * the one that is shown, and the one connection all of it is kept up to date by.
 *
 * While the connection does not stand, the same is asked for every few seconds instead.
 */
import { computed, reactive, ref, shallowReactive, shallowRef, watch } from 'vue'
import { defineStore } from 'pinia'
import { getKinds, getSessions, markRead, openStream, pinSession, startCommission } from './journal/client'
import type { Line } from './journal/client'
import { openJournal } from './journal/journal'
import type { Journal } from './journal/journal'
import type { AskEvent, BriefEntry, JournalEntry, KindAbilities, SessionRow } from './journal/types'
import { useOutsideStore } from './outside/store'
import { refused } from './refused'
import { HOLD_MS } from './sessions/groups'
import { askEphemeralCommission, consoleErrorCode, getCommissionDetail, getCommissionEvents, redirectCommission, settleRequest, takeBackCommission, tellCommission } from '@/api/console'
import type { Settled } from '@/api/console'
import { randomId } from '@/utils/randomId'

const POLL_MS = 3000
const DRAFTS_KEY = 'neko-agency-drafts'
const TAKING_KEY = 'neko-agency-taking'
const HANDING_KEY = 'neko-agency-handing'
const HANDING_OVER_KEY = 'neko-agency-handing-over'
function kept(key: string): unknown {
  try {
    return JSON.parse(sessionStorage.getItem(key) ?? 'null')
  } catch {
    return null
  }
}
function keep(key: string, what: unknown) {
  try {
    sessionStorage.setItem(key, JSON.stringify(what))
  } catch {
    // Nowhere to keep it: it lasts as long as the page.
  }
}
const draftsKept = () => Object.fromEntries(Object.entries(kept(DRAFTS_KEY) ?? {}).filter((each): each is [string, string] => typeof each[1] === 'string'))
/** A connection that comes back within this long was never missed. */
const PATIENCE_MS = 2500
/** What the built-in runtime can do, until the host says so itself. */
const HOUSE: KindAbilities = {
  owns_transcript: false, per_session_model: true, native_tools: false, counts_requests: true, redirect: true, ephemeral_ask: true,
  steer_mid_turn: true, host_compacts: true, images: true, resume: true, usage: 'full', asks_before: 'every_tool', model_route: 'host',
}

/** Something to do that another is to take over; `kind`: what the one before was. `text`: as the user has it by now in the form there; `of`: as it was. `spent`: the sign-in it used up, until `at` where that is known, as was found out at `since`. */
export interface Handing { session: string; kind: string; text: string; of: string; workdir: string; spent: { id: string; at: number | null; since: number } | null }
/**
 * That on its way to another: one is made for it, and is given it (`text`: as it was when that was pressed). `make`, `give`: the numbers these
 * two requests go by. `made`: its session, once it is here. `said`: it is not to be sent once more. `cut`: the window was loaded anew since,
 * and nobody goes on with it yet (`handOver.ts`).
 */
export interface HandingOver { session: string; text: string; make: string; give: string; made?: string; said?: boolean; cut?: boolean }
export type Say = 'tell' | 'redirect' | 'aside'
/**
 * Something the user said that is not among the entries yet. `back`: they took it back while nobody could tell whether the host
 * has it. It is not shown any more; where it turns out that it has, that is stopped (or, said to one at work, it is said, and is no
 * more to be sent). `after`: the last row of the journal there was as it was said. `had`: what was here as it was taken back: the last row
 * of the journal, and the numbers of what had been said from here by then, some of which that did not have yet. `commission`: what was
 * made of it.
 * `to`: the one it was said to. `request`: the number it goes by.
 * `known`: what the host said of it since, as no reply came: it does not have it, and will not; or that it cannot say.
 * `under`: what stood in the input as it was put back there, under that. `first`: what it has in it that no reply came to, and what
 * stands over that in it: the host is asked about those before it goes, and what it has is not said again. `bounced`: the words
 * are in the input again because nobody could say then, and not for the user wanting them back; true as long as that is said.
 */
export interface Sent { id: number; request: string; session: string; text: string; how: Say | 'start'; to?: string; state: 'going' | 'there' | 'failed' | 'back'; at: number; after: number; had?: { seen: number; own: string[] }; commission?: string; run?: number | null; failure?: unknown; known?: 'not' | 'never'; under?: string; first?: { id: number; under: string }[]; bounced?: boolean }
/**
 * Something that waits for its turn and is wanted back: from when the user said so until it is known what became of it, and what is
 * shown is of after that. It says only that this was asked for. What became of it the host is asked, each time.
 * `asked`: on its way to the host. `unsure`: nobody could say yet, or it waited still and may yet be taken back; `failure`: why, as long
 * as that is said; null: not any more, undefined: not yet. `back`: it is in the input again, and may stand among the entries still.
 */
export interface Taking { id: string; session: string; commission: string; given: boolean; text: string; state: 'asked' | 'unsure' | 'back'; failure: unknown }
/** Of before the page was loaded anew: the answers to all of these are lost. */
function takingKept(): [string, Taking][] {
  const all = kept(TAKING_KEY)
  return (Array.isArray(all) ? all as Partial<Taking>[] : []).flatMap((each) => {
    const { id, session, commission, given, text } = each ?? {}
    if (![id, session, commission, text].every((word) => typeof word === 'string')) return []
    return [[id!, shallowReactive<Taking>({ id: id!, session: session!, commission: commission!, given: given === true, text: text!, state: 'unsure', failure: undefined })]]
  })
}
const areWords = (...all: unknown[]) => all.every((each) => typeof each === 'string')
function handingKept(): Handing | null {
  const { session, kind, text, of, workdir, spent } = (kept(HANDING_KEY) ?? {}) as Partial<Handing>
  return areWords(session, kind, text, of, workdir) ? { session: session!, kind: kind!, text: text!, of: of!, workdir: workdir!, spent: spent && areWords(spent.id) ? spent : null } : null
}
function handingOverKept(): [string, HandingOver][] {
  const all = kept(HANDING_OVER_KEY)
  return (Array.isArray(all) ? all as Partial<HandingOver>[] : []).flatMap((each) => {
    const { session, text, make, give, made, said } = each ?? {}
    if (!areWords(session, text, make, give)) return []
    return [[session!, { session: session!, text: text!, make: make!, give: give!, ...(areWords(made) && { made }), said: said === true, cut: true }]]
  })
}
/** How the host says a commission stands, with why it could not be stopped. */
const standsAs = (failure: unknown) => (failure as { response?: { data?: { detail?: { status?: string } } } } | undefined)?.response?.data?.detail?.status
/** How a commission stands while it is not over: what is said goes to it. */
export const IN_HAND: ReadonlySet<string> = new Set(['queued', 'working', 'waiting_user', 'resting'])
/** Something to do of which it is not known whether the host has it. */
const isOpen = (each: Sent) => each.state !== 'failed' || (!refused(each.failure) && each.known !== 'not')
/** No reply came to it, or none yet and the user took it back: the host is asked what became of it, until it says so. */
const isUnsettled = (each: Sent) => !each.known && (each.state === 'failed' || each.state === 'back') && (each.failure ? !refused(each.failure) : each.state === 'back')
/** Why nobody can say, where no try has failed yet. */
const NO_REPLY = new Error('no reply yet')
/** Whether something was said in the same words. */
const isSame = (each: Sent, text: string) => each.text.trim() === text.trim()
/** A place in a conversation: something that was said or done, and the turn it is in. `found`: of what was looked for, where it stood as it was found. */
export interface Wanted { session: string; turn: string; entry: string; found?: { commission: string; cursor: number } }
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
  /** By the session it was of, what is being given to another just now: once is enough, whichever page began it. */
  const handingOver = shallowReactive(new Map<string, HandingOver>(handingOverKept()))
  /** Something to do that another familiar is to take over, on its way to the page where that one is summoned. It stays in this window. */
  const handing = ref<Handing | null>(handingKept())
  const journal = shallowRef<Journal | null>(null)
  /** Those answered a moment ago, kept among the waiting for that moment. */
  const held = shallowReactive(new Set<string>())
  const holding = new Map<string, ReturnType<typeof setTimeout>>()
  /** What was typed for each and not sent. Kept by the window, which may be sent to another familiar's address from outside. */
  const drafts = reactive(draftsKept())
  const sent = ref<Sent[]>([])
  const aside = ref<Aside | null>(null)
  /** Something the user took back that could not be stopped: whoever shows what is in hand says so. */
  const unstopped = shallowRef<{ commission: string; run: number | null; failure: unknown } | null>(null)
  /** What waits for its turn and is wanted back, by its entry. The words are kept as what was typed is: they may be nowhere else. */
  const takings = shallowReactive(new Map<string, Taking>(takingKept()))
  watch([() => [...takings.values()], drafts], ([all]) => {
    // Those first: going back into the input they make room there for the same words, which there may be only once.
    keep(TAKING_KEY, all.filter((each) => each.state !== 'back').map(({ id, session, commission, given, text }) => ({ id, session, commission, given, text })))
    keep(DRAFTS_KEY, Object.fromEntries(Object.entries(drafts).filter(([, text]) => text)))
  })
  watch(handing, (now) => keep(HANDING_KEY, now), { deep: true })
  watch(() => [...handingOver.values()], (all) => keep(HANDING_OVER_KEY, all))
  /** The sessions in which something is being taken back just now. */
  const taking = computed(() => new Set([...takings.values()].filter((each) => each.state !== 'unsure').map((each) => each.session)))
  /** What became of a question, as it was pushed: the last one of each session. */
  const settled = shallowReactive(new Map<string, AskEvent>())

  /**
   * Who the user wants at the top, or no more, for as long as the host has not answered that. It is shown over what the rows say of it
   * and never put into them: they are what the host told, and how new they are is all there is to go by.
   */
  const wishes = shallowReactive(new Map<string, { since: number | null; last: Promise<void> }>())
  const asWished = (row: SessionRow): SessionRow => {
    const wish = wishes.get(row.id)
    return wish ? { ...row, pinned_at: wish.since } : row
  }
  /** Without those that were just put away: such a row comes once more, saying so, and is as new as that. */
  const sessions = computed(() => [...rows.values()].filter((row) => !row.archived))
  /** With those that were put away for being out of use, and that the user wants at the top all the same. */
  const listed = computed(() => [...rows.values()].map(asWished).filter((row) => !row.archived || row.pinned_at))
  /**
   * Where the user asked to be taken last, until they are there or went somewhere themselves. The only word on that: whatever takes
   * them there asks after every wait whether it still is what it set out for.
   */
  const wanted = shallowRef<Wanted | null>(null)
  /** Those put away: not kept up to date, read when they are looked at. */
  const archived = ref<SessionRow[]>([])
  const shelfFailure = shallowRef<unknown>(null)
  const rowOf = (id: string) => {
    const row = rows.get(id) ?? archived.value.find((each) => each.id === id)
    return row ? asWished(row) : null
  }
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
  /** The one way in for a row, pushed, read or answered: it never takes the place of a newer one, and what was read here stays read. */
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
        // (The model the user set up with us is one more way it may work, where it can be used.)
        if ((kind.accounts?.count ?? 0) + (kind.accounts?.host && !kind.accounts.host.code ? 1 : 0) > 1) several.add(kind.name)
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
    void lookAgain()
    const [list, entries, kinds] = await Promise.all([loadSessions(), journal.value ? read(journal.value) : true, abilities.size ? true : loadKinds()])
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
        // Whatever becomes of something said, the row of its session is told anew with it.
        lookSoon()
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
      removed: (event) => {
        void readOn(event.session)
        void lookAgain()
      },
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
    void lookAgain()
    const entries = await (journal.value ? read(journal.value) : true)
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
    if (looking) clearTimeout(looking)
    looking = null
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
  /** Have what is shown as it is by now: what was given back before that stands there no more. */
  async function read(at: Journal): Promise<boolean> {
    const back = [...takings.values()].filter((each) => each.session === at.session && each.state === 'back')
    const done = await at.load()
    // (One that was closed meanwhile has read nothing.)
    if (done && journal.value === at) for (const each of back) if (takings.get(each.id) === each) takings.delete(each.id)
    return done
  }
  /** There is more to read of a session, if it is the one that is shown. */
  async function readOn(session: string) {
    const at = journal.value
    if (at?.session === session && !(await read(at)) && journal.value === at) poll()
  }
  /** Show one session (null: none), and listen to what happens in it. */
  function show(session: string | null) {
    // What they asked for in the one they leave is not gone to when they are back some time.
    if (wanted.value?.session !== session) wanted.value = null
    if ((journal.value?.session ?? null) === session) return
    journal.value?.close()
    aside.value = null
    journal.value = session ? begun(session) : null
    // Before there is a connection, `start` does it.
    if (!line) return
    connect()
    const mine = journal.value
    if (mine) void read(mine).then((done) => { if (!done && journal.value === mine) poll() })
  }

  // -- what the user does -----------------------------------------------------------------------
  let count = 0
  /** What the user said is written down now, however that came to be known: the copy shown meanwhile goes. */
  function reconcile() {
    const at = journal.value
    // (What waits to be sent is nowhere yet.)
    const open = sent.value.filter((each) => each.session === at?.session && !each.first && (isOpen(each) || each.known === 'not'))
    if (!at || !open.length) return
    const said = at.said()
    const known = new Set<number>()
    for (const mine of open) {
      const same = (each: { text: string }) => each.text.trim() === mine.text.trim()
      let found = said.find((brief) => brief.request === mine.request)
      if (mine.known === 'not' && !found) continue
      if (!found) {
        // By its words, where what is on record has no number. Not what no reply came to: it may be the same said from elsewhere, which
        // would be stopped for this where this is in the input again. The host says what became of it.
        if (mine.state === 'back' || mine.state === 'failed') continue
        found = said.find((brief) => !brief.request && !brief.earlier && same(brief) && (mine.commission ? brief.commission === mine.commission : brief.cursor > mine.after))
      }
      if (found && mine.state === 'back') {
        // On record, and not heard: whether it will be, once that is gone on with, only the host can say, and what the user has in the
        // input would be gone. (Handed over, it may have been over before it began: it is in the journal all the same.) Where it never says
        // so, it stays there, or goes with what it is in by now.
        const held = rows.get(mine.session)?.commission
        const isNotHeard = mine.how === 'start' ? held?.id !== found.commission || !IN_HAND.has(held.status) : found.unheard || found.unsaid
        if (isNotHeard && isUnsettled(mine)) continue
        if (found.unsaid && mine.how !== 'start') {
          known.add(mine.id)
          continue
        }
      }
      if (found) {
        if (mine.state === 'back') isHeard(mine, { commission_id: found.commission ?? undefined, run: found.run })
        else mine.state = 'there'
        // (Left as it was, it is not over.)
        if (mine.state !== 'back') known.add(mine.id)
        // Said twice in the same words: each has an entry of its own.
        for (const other of open) if (other !== mine && same(other)) other.after = Math.max(other.after, found.cursor)
        // Taken by the host, and more than a page has happened since: it stands further up.
      } else if (mine.state === 'there' && at.since() > mine.after) known.add(mine.id)
    }
    if (known.size) sent.value = sent.value.filter((each) => !known.has(each.id))
  }
  /** `entry`: what it says once more, as it was said there ("try again"). `request`: the number it goes by, where it may have been sent before: the host does it once. */
  async function say(session: string, text: string, how: Say | 'start', entry?: string, request = randomId()) {
    const said = text
    const row = rows.get(session)
    let commission = row?.commission?.id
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
    // The journal may not be read yet: then the list knows how far the session has come.
    const mine: Sent = { id: ++count, request, session, text, how, ...(how !== 'start' && { to: commission }), state: 'going', at: Date.now() / 1000, after: Math.max(journal.value?.last.value ?? 0, row?.cursor ?? 0) }
    // What no reply came to, said once more: alone, or among other words where it was put back into the input. Not where more is asked
    // for with it than was (to leave off for it what is being done). Whatever is in hand by now: it is the same familiar that heard it.
    const isAgain = (each: Sent) => how !== 'redirect' || each.how === 'redirect'
    // (Said another time while that is asked, it is that; also where it stands among other words there.)
    if (sent.value.some((each) => each.session === session && each.first && isAgain(each) && (isSame(each, text) || hasLines(each.text, text.trim())))) return
    const again = sent.value.filter((each) => each.session === session && isUnsettled(each) && isAgain(each) && (isSame(each, text) || without(text, atStart(each)) !== null))
    if (again.length) mine.first = again.map((each) => ({ id: each.id, under: isSame(each, text) ? '' : atStart(each).under! }))
    sent.value.push(mine)
    const now = () => sent.value.find((each) => each.id === mine.id)
    if (again.length) {
      // (Not shown beside it.)
      for (const each of again) Object.assign(each, { state: 'back', under: undefined, bounced: undefined })
      await Promise.all(again.map(settle))
      const whole = now()
      // The host has all of it, or the user took it back.
      if (!whole) return
      if (firstOf(whole).some(isUnsettled)) {
        putBack(whole, true)
        return lookSoon()
      }
      // (Of the others nobody will ever say.)
      for (const each of firstOf(whole)) if (each.how !== 'start') forget(each.id)
      if (how === 'start' && whole.to) {
        // The rest is for what began with the words before it, unless that is over by now: the list says so. (Where it cannot be
        // read, and that is not in it yet, it is taken to be under way: the host has just said that it began.)
        await loadSessions()
        if (!now()) return
        const held = rows.get(session)?.commission
        if (held?.id === whole.to ? IN_HAND.has(held.status) : failure.value) {
          whole.how = how = 'tell'
          commission = whole.to
        } else whole.to = undefined
      }
      whole.first = undefined
      ;({ text } = whole)
    }
    // Of what went nowhere, in the same words: it is said now. (And taken back, and never heard of again: taken for this, this would be
    // stopped. In other words it is still to be stopped, should it turn up; and what the host can be asked about goes by its number.)
    sent.value = sent.value.filter((each) => (each.state !== 'back' && each.state !== 'failed') || each.session !== session || !isSame(each, text) || !each.failure || isUnsettled(each))
    try {
      if (how === 'start') {
        const { commission_id: made, run } = await startCommission(session, text, mine.request, ...(entry && text === said ? [entry] : []))
        const shown = now()
        if (shown?.state === 'back') isHeard(shown, { commission_id: made, run })
        else if (shown) Object.assign(shown, { commission: made, run })
      } else if (!commission) throw new Error('nothing in hand')
      else if (how === 'redirect') await redirectCommission(commission, text, true, mine.request)
      // From the input, which gives way to a question: none was seen.
      else await tellCommission(commission, text, { question_id: null, request: mine.request })
      const shown = now()
      // (Taken back, and not known yet whether that is to be stopped: it is asked about.)
      if (shown && shown.state !== 'back') shown.state = 'there'
      reconcile()
      if (!live.value) void catchUp()
    } catch (reason) {
      const shown = now()
      if (shown?.state === 'back') {
        if (refused(reason)) forget(mine.id)
        else shown.failure = reason
      } else if (shown) Object.assign(shown, { state: 'failed', failure: reason })
      // Written down already, it was let go of here. The host says itself that it went nowhere all the same, and why.
      // Where no reply came, that may have been the same said from elsewhere: it is let go of again if it is there by its number.
      else if (mine.state === 'there' || (mine.state !== 'back' && refused(reason))) {
        sent.value.push({ ...mine, state: 'failed', failure: reason })
        reconcile()
      }
      const left = now()
      if (left && isUnsettled(left)) void settle(left).then(lookSoon)
    }
  }
  /** What the host says became of something no reply came to. It is not taken any more, where it was not: said again, it is heard once. Null where nobody can say. */
  async function ask(mine: Sent): Promise<Settled | null> {
    try {
      const answer = await settleRequest(mine.request, mine.to)
      return answer.state === 'going' ? null : answer
    } catch (reason) {
      if (refused(reason)) mine.known = 'never'
      return null
    }
  }
  /** What it has in it that the host is asked about first. */
  const firstOf = (whole: Sent) => sent.value.filter((each) => whole.first?.some((at) => at.id === each.id))
  /**
   * The host has something no reply came to: it is not to be said once more. It leaves what is about to be said, and the input. Taken back
   * and not said again, what was made of it is stopped: also where nobody could say as it was said again, and the user changed it in the
   * input since; and not where the user told that more since. While nobody can say whether that arrived, it is left as it is, and asked
   * about once more. Else it is shown until it is among the entries.
   */
  function isHeard(mine: Sent, { commission_id: made, run }: Partial<Settled>) {
    const { session, how } = mine
    const wholes = sent.value.filter((each) => each.first?.some((at) => at.id === mine.id))
    for (const whole of wholes) {
      const { under } = whole.first!.find((at) => at.id === mine.id)!
      const gone = { under, text: mine.text }
      whole.first = whole.first!.filter((at) => at.id !== mine.id)
      whole.text = isSame(mine, whole.text) ? '' : without(whole.text, gone) ?? whole.text
      whole.first = whole.first.map((at) => ({ ...at, under: without(at.under, gone) ?? at.under }))
      if (whole.how === 'start' && how === 'start') whole.to = made
      if (!whole.text) forget(whole.id)
    }
    const inInput = mine.state === 'back' && !wholes.length
    if (inInput && how === 'start' && !(made && isToldMore(mine, made)) && (mine.bounced === undefined || without(drafts[session] ?? '', mine) === null)) {
      if (made && toldSince(mine, made).length) return lookSoon()
      forget(mine.id)
      if (made) void callOff(mine, made, run)
      return
    }
    undraft(mine)
    if (inInput && how !== 'start') return forget(mine.id)
    Object.assign(mine, { state: 'there', failure: undefined, under: undefined, bounced: undefined, ...(how === 'start' && { commission: made, run }) })
  }
  /** What the user said to what was made of something, after they took that back, and is not known to have gone nowhere. */
  const toldSince = (mine: Sent, made: string) => sent.value.filter((each) => each.to === made && !mine.had?.own.includes(each.request) && isOpen(each) && each.state !== 'back')
  /** Whether that was told more since: then it is to go on. */
  const isToldMore = (mine: Sent, made: string) => toldSince(mine, made).some((each) => each.state !== 'going' && !isUnsettled(each))
    || (journal.value?.session === mine.session && journal.value.said().some((each) => each.commission === made && !each.unsaid && !each.earlier && each.cursor > (mine.had?.seen ?? mine.after)
      && (each.request ? each.request !== mine.request && !mine.had?.own.includes(each.request) : !isSame(mine, each.text))))
  /** As of now it is in the input again. */
  const takenBack = (mine: Sent) => Object.assign(mine, {
    state: 'back', had: {
      seen: Math.max(mine.after, journal.value?.session === mine.session ? journal.value.last.value : 0),
      // (Not what the host refused: it has none of that.)
      own: sent.value.filter((each) => each.session === mine.session && each.how !== 'start' && !each.first && isOpen(each)).map((each) => each.request),
    },
  })
  /** Something that was not sent yet, into the input again. What it has in it that no reply came to stands there as if put back by itself. */
  function putBack(whole: Sent, bounced?: boolean) {
    const under = drafts[whole.session]
    draft(whole.session, whole.text)
    for (const each of firstOf(whole)) Object.assign(takenBack(each), { under: joined(under, whole.first!.find((at) => at.id === each.id)!.under), bounced })
    forget(whole.id)
  }
  async function settle(mine: Sent) {
    const answer = await ask(mine)
    // It may have turned up in the journal, or been let go of, meanwhile.
    if (!answer || !isUnsettled(mine) || !sent.value.some((each) => each.id === mine.id)) return
    if (answer.state === 'not_taken') {
      if (mine.state === 'back') forget(mine.id)
      else mine.known = 'not'
      return
    }
    isHeard(mine, answer)
    // Left as it was, it is asked about once more in a while, and not at once: catching up asks as well.
    if (isUnsettled(mine) && sent.value.some((each) => each.id === mine.id)) return
    reconcile()
    if (!live.value) void catchUp()
  }
  /**
   * Back into the input, where the user sees to whom it goes now: something else may be in hand than when it was said. Nobody is
   * to go on with it: what the host made of it is stopped, as soon as it is known that it made anything of it.
   */
  function takeBack(id: number) {
    const mine = sent.value.find((each) => each.id === id)
    if (!mine) return
    if (mine.first) return putBack(mine)
    mine.under = drafts[mine.session] ?? ''
    draft(mine.session, mine.text)
    const { commission, run } = mine
    if (isOpen(mine) && !commission && (mine.how === 'start' || isUnsettled(mine))) takenBack(mine)
    else forget(id)
    lookSoon()
    if (commission) void callOff(takenBack(mine), commission, run)
  }
  const draft = (session: string, text: string) => { drafts[session] = [drafts[session], text].filter(Boolean).join('\n') }
  const joined = (...parts: (string | undefined)[]) => parts.filter(Boolean).join('\n')
  /**
   * The rest of what is written, without something that was put back there. Null where it does not stand there as it was put: with anything
   * of that changed since, it is something else. Where what stands over it was changed, it is found by its lines, if that is one place,
   * and nothing over it read the same as it was put there.
   */
  function without(all: string, { under, text }: Pick<Sent, 'under' | 'text'>): string | null {
    if (under === undefined) return null
    const put = joined(under, text)
    if (all === put || all.startsWith(`${put}\n`)) return joined(under, all.slice(put.length + 1))
    const at = `\n${all}\n`.indexOf(`\n${text}\n`)
    if (at < 0 || `\n${all}\n`.includes(`\n${text}\n`, at + 1) || hasLines(under, text)) return null
    return joined(all.slice(0, Math.max(0, at - 1)), all.slice(at + text.length + 1))
  }
  /** Where it stands in what is sent, which begins with a word. */
  const atStart = ({ under, text }: Sent) => ({ under: under?.trimStart(), text })
  /** It is gone from the input: what was put back after it stands under less. */
  function moveUp(mine: Sent) {
    for (const each of sent.value) if (each.session === mine.session && each.id !== mine.id && each.under !== undefined) each.under = without(each.under, mine) ?? each.under
  }
  /** It was said after all: not to be sent once more. */
  function undraft(mine: Sent) {
    const left = without(drafts[mine.session] ?? '', mine)
    if (left !== null) drafts[mine.session] = left
    moveUp(mine)
  }
  /** What nobody heard, back into the input as well. It stays where it was said: nothing of it is taken back. */
  const sayAgain = (session: string, texts: readonly string[]) => { for (const text of texts) if (!isDrafted(session, [text])) draft(session, text) }
  /** On lines of its own, as it is put there: words that merely stand within others are other words. */
  const hasLines = (all: string, text: string) => `\n${all}\n`.includes(`\n${text}\n`)
  const isDrafted = (session: string, texts: readonly string[]) => texts.every((text) => hasLines(drafts[session] ?? '', text))
  /** What of the user's stands in an entry: what they said and did not take back, or what they answered. */
  const saidIn = (entry: JournalEntry) => (entry.type === 'ask' ? entry.answer : entry.type === 'brief' && entry.from === 'user' && !entry.gone ? entry.text : null) ?? ''
  /**
   * Whether what was said in a turn was said again after that, by the user or by "try again": then nobody is to say it once more.
   * By what is here of the turns after it: of one that is not read yet only the beginning is known, which may be cut off right
   * where it would seem to be the same.
   */
  function isSaidSince(turn: string, text: string): boolean {
    const turns = journal.value?.turns.value ?? []
    const at = turns.findIndex((each) => each.id === turn)
    return at >= 0 && turns.slice(at + 1).some((later) => later.entries.value.some((entry) => hasLines(saidIn(entry), text)))
  }
  /**
   * The same of what waits for its turn. All that was said to the commission where it is what that was given: it is stopped then,
   * and nobody hears the rest either (but for what was said to an earlier one, which waits there as it did). Fails where that is not so, or nobody can say yet: then it stays where it is, and where nobody
   * can say, that is found out as soon as somebody can (`unsureOf`: why nobody could).
   * Once at a time in a session, whichever page of it began it, and until what is shown is of after that: what stands there still
   * could be taken back twice, and would be in the input twice.
   */
  async function takeBackWaiting(session: string, entry: BriefEntry) {
    const { commission } = entry
    if (!commission || taking.value.has(session)) return
    const words = entry.given ? journal.value?.said().filter((each) => each.commission === commission && each.turn === null && !each.earlier) ?? [entry] : [entry]
    const before = words.some((each) => takings.has(each.id))
    const marks = words.map(({ id, given, text }) => shallowReactive<Taking>({ id, session, commission, given: given === true, text, state: 'asked', failure: undefined }))
    for (const each of marks) {
      // (In the order they were said, also where one was wanted back before.)
      takings.delete(each.id)
      takings.set(each.id, each)
    }
    const held = rows.get(session)?.commission
    let failure: unknown = null
    /** Whether nobody goes on with it, by the answer. Null: that does not say. */
    let told: boolean | null
    /** The host answered that it is heard, or will be: of one that is at work, nothing more is to come of it. */
    let sure = false
    try {
      const { stopped } = await takeBackCommission(commission, entry.given ? { run: held?.id === commission ? held.run : null } : { entry: entry.id })
      // Over before that came, it was done: there is nothing to say again.
      told = stopped !== false
    } catch (reason) {
      failure = reason
      const code = consoleErrorCode(reason)
      // Down as stopped, though something of it is still to be closed: nobody goes on with it. Where not even that was written, it goes on.
      if (code === 'stop_unclosed') told = standsAs(reason) === 'cancelled'
      // That there is nothing to take back is said as well where that was done before, and the answer to that was lost.
      else told = !refused(reason) || code === 'begun' || code === 'kept' || code === 'no_commission' ? null : false
      sure = !before && (code === 'begun' || code === 'kept')
    }
    // Nor does it say what became of it where it was wanted back before, and nobody could say.
    if (told === false && before) told = null
    if (told) giveBack(marks)
    else if (told === false) for (const each of marks) takings.delete(each.id)
    const back = told ?? await lookUp(marks, failure, sure)
    if (!back) {
      void readOn(session)
      // What was told of it on the way of that answer went by unheard.
      lookSoon()
    }
    if (failure && !(told === null && back)) throw failure
  }
  function giveBack(marks: readonly Taking[]) {
    for (const each of marks) {
      draft(each.session, each.text)
      // Shown anew, a session is read anew.
      if (journal.value?.session === each.session) takings.set(each.id, shallowReactive<Taking>({ ...each, state: 'back', failure: null }))
      else takings.delete(each.id)
    }
    for (const session of new Set(marks.map((each) => each.session))) void readOn(session)
  }
  /**
   * What became of what is wanted back of one commission, as the host has it on record; and what follows from that. Whether nobody goes on with any of it.
   * While it waits, a request the answer to which was lost may still be on its way: what it comes to is looked up again then.
   */
  async function lookUp(marks: readonly Taking[], failure?: unknown, sure = false): Promise<boolean> {
    let found: Awaited<ReturnType<typeof onRecord>> | null = null
    try {
      found = await onRecord(marks)
    } catch (reason) {
      failure ??= reason
    }
    // Wanted back once more meanwhile, it is for that one to say.
    const mine = marks.filter((each) => takings.get(each.id) === each)
    const gone = mine.filter((each) => found?.gone.has(each.id))
    giveBack(gone)
    for (const each of mine) {
      if (gone.includes(each)) continue
      if (found && !found.waits && (sure || !found.unheard.has(each.id))) takings.delete(each.id)
      else {
        each.state = 'unsure'
        if (each.failure === undefined) each.failure = failure ?? null
      }
    }
    if (!found) lookSoon()
    return gone.length === mine.length
  }
  /**
   * Which of these nobody goes on with, whether their commission waits for its turn still, and which its familiar does not have yet. What is shown does not tell: a
   * commission goes from one session to another, and no two things are read at the same moment. Fails where that cannot be told.
   */
  async function onRecord(marks: readonly Taking[]): Promise<{ gone: ReadonlySet<string>; waits: boolean; unheard: ReadonlySet<string> }> {
    const all = new Set(marks.map((each) => each.id))
    const commission = marks[0]!.commission
    try {
      const { status, session_id: at, unheard: said } = await getCommissionDetail(commission)
      // What it was given is taken back by stopping it, and of one that is stopped nobody hears a word.
      if (status === 'cancelled') return { gone: all, waits: false, unheard: new Set() }
      const gone = new Set<string>()
      for (const { id, given } of marks) {
        if (given) continue
        const seq = Number(id.slice(id.lastIndexOf(':') + 1))
        // The row of a word that was taken back is not among them any more.
        const { items } = await getCommissionEvents(commission, { after: seq - 1, limit: 1 })
        if (items[0]?.seq !== seq) gone.add(id)
      }
      // (Nor has it begun while the user is asked who is to do it: it is in no session then. At work, it asks from one.)
      return { gone, waits: status === 'queued' || (status === 'waiting_user' && !at), unheard: new Set((said ?? []).map((seq) => `${commission}:${seq}`)) }
    } catch (failure) {
      if (consoleErrorCode(failure) === 'no_commission') return { gone: all, waits: false, unheard: new Set() }
      throw failure
    }
  }
  const unsure = () => [...takings.values()].filter((each) => each.state === 'unsure')
  /** Other requests no reply came to, by their numbers: asked about for as long as it takes. */
  const asking = new Map<string, { commission?: string; tell: (what: Settled | null) => void }>()
  /** What became of a request, once the host can say; null where it never will. */
  const whenKnown = (request: string, commission?: string) => new Promise<Settled | null>((tell) => {
    asking.set(request, { commission, tell })
    lookSoon()
  })
  const askAll = () => Promise.all([...asking].map(async ([request, { commission, tell }]) => {
    let what: Settled | null = null
    try {
      what = await settleRequest(request, commission)
      if (what.state === 'going') return
    } catch (reason) {
      if (!refused(reason)) return
    }
    if (asking.delete(request)) tell(what)
  }))
  /** Of all of which nobody could say. */
  async function lookAgain() {
    if (looking) clearTimeout(looking)
    looking = null
    const open = unsure()
    await Promise.all([
      ...[...new Set(open.map((each) => each.commission))].map((commission) => lookUp(open.filter((each) => each.commission === commission))),
      ...sent.value.filter(isUnsettled).map(settle),
      askAll(),
    ])
    if (sent.value.some(isUnsettled) || asking.size) lookSoon()
  }
  let looking: ReturnType<typeof setTimeout> | null = null
  function lookSoon() {
    if (started && (unsure().length || sent.value.some(isUnsettled) || asking.size)) looking ??= setTimeout(() => {
      looking = null
      if (document.hidden) lookSoon()
      else void lookAgain()
    }, POLL_MS)
  }
  /** Why nobody could say yet what became of something that is wanted back there. */
  const unsureOf = (session: string) => unsure().find((each) => each.session === session && each.failure)?.failure
    ?? sent.value.filter((each) => each.session === session && each.bounced && isUnsettled(each)).map((each) => each.failure ?? NO_REPLY)[0] ?? null
  /** The user goes on with something else: that is not said any more. It is looked up all the same. */
  function hush(session: string) {
    for (const each of unsure()) if (each.session === session) each.failure = null
    for (const each of sent.value) if (each.session === session && each.bounced) each.bounced = false
  }
  /**
   * What was made of something that is taken back, is stopped. `run`: the one that began with it, where its reply told. Gone on with
   * elsewhere since, it is another one. Told more from another window since, of which this page may know nothing, it goes on: it has this.
   */
  async function callOff(mine: Sent, commission: string, run?: number | null) {
    const { session, had = { seen: mine.after, own: [] } } = mine
    const held = () => rows.get(session)?.commission
    let of = run ?? null
    try {
      // Else the list says which run of it that is, and may not have it yet.
      if (of === null && held()?.id !== commission) await loadSessions()
      if (of === null && held()?.id === commission) of = held()?.run ?? null
      await takeBackCommission(commission, { run: of, ...had })
      if (!live.value) void catchUp()
    } catch (failure) {
      const code = consoleErrorCode(failure)
      if (code === 'told_since') undraft(mine)
      // Over, and taken up again since: that was somebody else.
      else if (code !== 'not_taken') unstopped.value = { commission, run: of, failure }
    }
  }
  const forget = (id: number) => { sent.value = sent.value.filter((each) => each.id !== id) }

  /** At the top of the list, or no more: at once here. Fails where the host did not take what was chosen last: then it is as the host has it. */
  async function pin(session: string, on: boolean) {
    // One after the other: what the user chose last is what the host hears last.
    const asked = (wishes.get(session)?.last ?? Promise.resolve()).then(() => pinSession(session, on))
    const wish = { since: on ? Date.now() / 1000 : null, last: asked.then(() => {}, () => {}) }
    wishes.set(session, wish)
    try {
      const { session: row } = await asked
      // Not here any more, it is brought back only by what is newer than its going.
      if (row && (rows.has(session) || row.rev > listedTo)) putRow(row)
      if (!live.value) void loadSessions()
    } catch (reason) {
      // They chose anew since: what became of this one is said no more.
      if (wishes.get(session) === wish) throw reason
    } finally {
      if (wishes.get(session) === wish) wishes.delete(session)
    }
  }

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
    rows, sessions, listed, asOf: () => listedTo, wanted, pin, archived, rowOf, loadArchived, loaded, failure, shelfFailure, live, journal, held, drafts, sent, aside, unstopped, taking, unsureOf, whenKnown, hush, settled, abilitiesOf, several, handing, handingOver,
    again, readOn, start, stop, show, loadSessions, loadKinds, say, sayAgain, isDrafted, isSaidSince, takeBack, takeBackWaiting, forget, seen,
  }
})
