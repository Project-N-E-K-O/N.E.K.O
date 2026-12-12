/**
 * What the timeline of the task agents says, worked out for the pages.
 *
 * The host gives what happened, in order (`getTimeline`), and who waits for
 * whom now (`getWaits`). How the familiars stood at an earlier moment is
 * not kept anywhere: it is worked out here from the entries up to that
 * moment, for replaying them. An entry of a kind this page does not know
 * changes nothing and is listed by the name of its kind.
 */
import type { SceneStanding, TimelineEntry } from '@/api/console'

/** How a familiar is drawn. */
export type CatLook =
  | 'working' | 'waiting_user' | 'idle' | 'asleep' | 'compacting' | 'resting' | 'queued'
  | 'landing' | 'resolving' | 'held' | 'unlanded'
  // Not there yet: the one that would be opened beside a busy one, should the user say so.
  | 'unborn'

export interface SceneCat {
  look: CatLook
  /** What it said last, or was asked; shown above it for a while. */
  said: string
  saidAt: number
}

/** How long what a familiar said stays above it, in seconds of the timeline. */
export const SAID_SECONDS = 30

/** New successful deliveries only; kept/discarded/expired trees are not successes. */
export function newLandingCues(previous: TimelineEntry[], current: TimelineEntry[], historicalThrough?: string): Map<string, string> {
  const known = new Set(previous.map(entry => entry.cursor))
  const cues = new Map<string, string>()
  // Landed is an event-table entry; message row IDs do not order successful deliveries.
  const eventRow = (cursor: string) => {
    const match = /^e(\d+)\.m\d+$/.exec(cursor)
    return match ? BigInt(match[1]!) : null
  }
  const baseline = historicalThrough === undefined ? undefined : eventRow(historicalThrough)
  for (const entry of current) {
    if (known.has(entry.cursor) || entry.kind !== 'landed' || !entry.session_id) continue
    if (baseline !== undefined) {
      const row = eventRow(entry.cursor)
      if (baseline === null || row === null || row <= baseline) continue
    }
    cues.set(entry.session_id, entry.cursor)
  }
  return cues
}

const SAYS = new Set(['reported', 'message', 'asked_session', 'asked_user'])
// How the host says a familiar stood where the entries begin.
const LOOKS_AT_START = new Set(['working', 'waiting_user', 'resting', 'queued'])

function put(cats: Map<string, SceneCat>, id: string | null | undefined, look?: CatLook): SceneCat | null {
  if (!id) return null
  let cat = cats.get(id)
  if (!cat) {
    cat = { look: look ?? 'idle', said: '', saidAt: 0 }
    cats.set(id, cat)
  } else if (look) {
    cat.look = look
  }
  return cat
}

/**
 * Put a familiar whose commission ended at rest; unless it is stuck over what it changed in its
 * worktree, which waits there for the user: it is drawn as waiting then.
 */
function atRest(cats: Map<string, SceneCat>, entry: TimelineEntry) {
  const look = cats.get(entry.session_id ?? '')?.look ?? ''
  if (entry.detail?.outcome === 'blocked' && (look === 'held' || look === 'unlanded')) return
  put(cats, entry.session_id, 'idle')
}

/**
 * Return how each session stood once the entries up to `index` had happened.
 *
 * A session that no entry up to there names is not in the answer: whoever
 * draws it decides whether it was there already. One that asked the user
 * is at work again once it is answered (`answered`), or goes on (`started`).
 * A session is at one commission at a time: another that waits for its turn
 * in it, is asked about there (whether another familiar is to do it beside
 * it), or is called off there, leaves it as it stands.
 */
export function sceneAt(entries: TimelineEntry[], index: number, base: SceneStanding[] = []): Map<string, SceneCat> {
  const cats = new Map<string, SceneCat>()
  // The commission each session is at, by session.
  const atWork = new Map<string, string | null>()
  // Which worktree (and its commission) a session is currently drawn as waiting/resolving over.
  const pendingTree = new Map<string, { tree: string; commissionId: string | null }>()
  // How they stood where the entries begin, when that is not the beginning of the record.
  for (const standing of base) {
    if (!LOOKS_AT_START.has(standing.look)) continue
    put(cats, standing.session_id, standing.look as CatLook)
    atWork.set(standing.session_id, standing.commission_id)
  }
  const busyWithAnother = (entry: TimelineEntry) =>
    Boolean(entry.session_id) && atWork.has(entry.session_id as string) && atWork.get(entry.session_id as string) !== entry.commission_id
  const waitingOnAnotherCommission = (entry: TimelineEntry) => {
    const waiting = entry.session_id ? pendingTree.get(entry.session_id) : undefined
    return Boolean(waiting?.commissionId && entry.commission_id && waiting.commissionId !== entry.commission_id)
  }
  const last = Math.min(index, entries.length - 1)
  for (let at = 0; at <= last; at++) {
    const entry = entries[at]
    const id = entry.session_id
    const entryTree = typeof entry.detail?.tree === 'string' ? entry.detail.tree : ''
    switch (entry.kind) {
      case 'filed': put(cats, id); break
      case 'queued': put(cats, id, busyWithAnother(entry) ? undefined : 'queued'); break
      case 'started':
        put(cats, id, 'working')
        if (id) {
          atWork.set(id, entry.commission_id)
          pendingTree.delete(id)
        }
        break
      // Of one at another commission, what waits for it is asked about: it is still at its own.
      case 'asked_user': put(cats, id, busyWithAnother(entry) ? undefined : 'waiting_user'); break
      // Answered: at work again (what a tool asked is answered so; a report's answer is followed by `started`).
      case 'answered': {
        const cat = busyWithAnother(entry) ? null : put(cats, id)
        if (cat?.look === 'waiting_user') cat.look = 'working'
        break
      }
      case 'resting': put(cats, id, 'resting'); break
      case 'rest_over': put(cats, id, 'idle'); if (id) pendingTree.delete(id); break
      case 'ended':
        if (busyWithAnother(entry)) break
        if (id) atWork.delete(id)
        if (waitingOnAnotherCommission(entry)) break
        atRest(cats, entry)
        if (id) {
          const look = cats.get(id)?.look
          if (look !== 'held' && look !== 'unlanded') pendingTree.delete(id)
        }
        break
      // What a familiar changed in a worktree of its own: merged where it clashed, left for the user.
      case 'landing_conflict':
        if (!busyWithAnother(entry)) {
          put(cats, id, 'resolving')
          if (id) {
            if (entryTree || entry.commission_id) pendingTree.set(id, { tree: entryTree, commissionId: entry.commission_id })
            else pendingTree.delete(id)
          }
        }
        break
      case 'not_landed':
        if (!busyWithAnother(entry)) {
          put(cats, id, 'unlanded')
          if (id) {
            if (entryTree || entry.commission_id) pendingTree.set(id, { tree: entryTree, commissionId: entry.commission_id })
            else pendingTree.delete(id)
          }
        }
        break
      case 'landing_held':
        if (!busyWithAnother(entry)) {
          put(cats, id, 'held')
          if (id) {
            if (entryTree || entry.commission_id) pendingTree.set(id, { tree: entryTree, commissionId: entry.commission_id })
            else pendingTree.delete(id)
          }
        }
        break
      // The user decided on it, or it expired, maybe long after: of one at another commission by then, that one says how it stands.
      case 'landed': case 'tree_discarded': case 'tree_kept': case 'tree_expired':
        if (!busyWithAnother(entry)) {
          const waiting = id ? pendingTree.get(id) : undefined
          if (waiting?.tree && entryTree && waiting.tree !== entryTree) break
          if (waiting?.commissionId && entry.commission_id && waiting.commissionId !== entry.commission_id) break
          const cat = put(cats, id)
          if (cat && ['resolving', 'held', 'unlanded'].includes(cat.look)) cat.look = atWork.has(id ?? '') ? 'working' : 'idle'
          if (id) pendingTree.delete(id)
        }
        break
      // A member of a team, or another one a familiar started, ends so.
      case 'child_returned':
        if (busyWithAnother(entry)) break
        if (id) atWork.delete(id)
        if (waitingOnAnotherCommission(entry)) break
        atRest(cats, entry)
        // Its commission is over: what is decided on its worktree later leaves it at rest.
        if (id) {
          const look = cats.get(id)?.look
          if (look !== 'held' && look !== 'unlanded') pendingTree.delete(id)
        }
        break
      case 'ask_answered':
        if (waitingOnAnotherCommission(entry)) break
        atRest(cats, entry)
        if (id) {
          const look = cats.get(id)?.look
          if (look !== 'held' && look !== 'unlanded') pendingTree.delete(id)
        }
        break
      case 'child_started':
        put(cats, id)
        // The one it started is there from now on.
        if (entry.peer?.type === 'session') put(cats, entry.peer.session_id)
        break
      // Any other kind, known or not, leaves everyone as they stood.
      default: break
    }
    if (SAYS.has(entry.kind) && entry.text) {
      const cat = put(cats, id)
      if (cat) {
        cat.said = entry.text
        cat.saidAt = entry.at
      }
    }
  }
  // What was said long before the moment shown is not above it any more.
  const now = last >= 0 ? entries[last].at : 0
  for (const cat of cats.values()) {
    if (cat.said && cat.look !== 'waiting_user' && now - cat.saidAt > SAID_SECONDS) cat.said = ''
  }
  return cats
}

/**
 * Return the sessions that were not there before the entries came to them, each with where
 * it came in.
 *
 * `whole` says the entries begin where the record begins: whoever they name was not there
 * before it was first named. Where they begin later, only one that another started among
 * them is known to be new; one that is merely named may have stood by all along.
 */
export function firstSeen(entries: TimelineEntry[], whole: boolean): Map<string, number> {
  const seen = new Map<string, number>()
  entries.forEach((entry, index) => {
    for (const id of [whole ? entry.session_id : null, entry.kind === 'child_started' ? entry.peer?.session_id : null]) {
      if (id && !seen.has(id)) seen.set(id, index)
    }
  })
  return seen
}

/** A familiar the timeline names that is not on the board any more: what is known of it. */
export interface Ghost {
  id: string
  name: string
  preset: string
  project: string | null
  parent: string | null
}

/** Return the sessions the entries name that `known` does not hold, with what the entries say of them. */
export function ghostsOf(entries: TimelineEntry[], known: Set<string>): Ghost[] {
  const found = new Map<string, Ghost>()
  const note = (id: string | null | undefined, project: string | null): Ghost | null => {
    if (!id || known.has(id)) return null
    let ghost = found.get(id)
    if (!ghost) {
      ghost = { id, name: '', preset: '', project, parent: null }
      found.set(id, ghost)
    }
    return ghost
  }
  for (const entry of entries) {
    const own = note(entry.session_id, entry.project)
    if (own && !own.name && entry.kind === 'filed') own.name = entry.text
    if (entry.kind === 'child_started' && entry.peer?.type === 'session') {
      const child = note(entry.peer.session_id, entry.project)
      if (child) {
        child.name = entry.text || child.name
        child.preset = typeof entry.detail?.preset === 'string' ? entry.detail.preset : child.preset
        child.parent = entry.session_id
      }
    }
  }
  return [...found.values()]
}

/**
 * Return whether the list of what happened has a line for an entry.
 *
 * Where each commission of hers goes is decided as it comes (`orchestrated`),
 * and the lines of the commission itself say where it went: that entry is kept
 * for replaying and looking into what was decided, and is told only when the
 * commission went elsewhere than was decided. The host says where only then
 * (`placed`), also where it went on as decided, but in another familiar.
 */
export function toldInFeed(entry: TimelineEntry): boolean {
  if (entry.kind !== 'orchestrated') return true
  const placed = entry.detail?.placed
  return typeof placed === 'string' && placed !== ''
}

type Translate = (key: string, named?: Record<string, unknown>) => string
type Exists = (key: string) => boolean

/**
 * Return one line for an entry: who did what to whom, in the words of the user's language.
 *
 * `nameOf` gives the name a session is shown by. An entry of a kind the
 * page has no words for is told by the name of its kind.
 */
export function describeEntry(
  entry: TimelineEntry, nameOf: (sessionId: string | null | undefined) => string, t: Translate, te: Exists,
): string {
  const who = nameOf(entry.session_id)
  const peer = entry.peer?.type === 'user' ? t('power.activity.you') : nameOf(entry.peer?.session_id)
  let text = entry.text
  // What a tool asked answered with a choice (allow once, deny): said in words.
  const choice = entry.detail?.choice
  if (entry.kind === 'answered' && !text && typeof choice === 'string') {
    // An approval by its choice; a plugin's request for confirmation by yes or no.
    const key = [`power.space.familiars.choices.${choice}`, `power.ask.confirm.${choice}`].find(each => te(each))
    if (key) text = t(key)
  }
  if (entry.kind === 'asked_user' && entry.detail?.question_kind === 'permission') {
    // A request for approval is recorded by its kind (and, of an MCP server, which): said in words here.
    const [category, ...rest] = text.split(':')
    const named = [`power.runtime.permissions.categories.${category}`, `power.ask.categories.${category}`].find(key => te(key))
    if (named) text = [t(named), ...rest].join(': ')
  }
  if (entry.kind === 'staffing') {
    // What the user said to a change of who works on a project: said as what was proposed, and their answer.
    const detail = entry.detail ?? {}
    const proposed = `power.activity.staffing.${String(detail.action ?? '')}`
    const answer = `power.activity.staffing.${detail.allowed === true ? 'allowed' : 'declined'}`
    if (te(proposed) && te(answer)) {
      const what = t(proposed, { text, project: String(detail.project ?? entry.project ?? ''), into: String(detail.into ?? '') })
      return t(answer, { what })
    }
  }
  let key = `power.activity.kinds.${entry.kind}`
  // How it ended is part of what is said: done, failed, stopped, stuck. Of a project that got its
  // leader, or of what a familiar changed that was not merged, why; of an inspection, what it found;
  // of a landing, whether the user had it done.
  const how = entry.detail?.[VARIANT_OF[entry.kind] ?? 'outcome']
  const outcome = how === true ? 'user' : typeof how === 'string' ? how : ''
  if (outcome && te(`${key}_${outcome}`)) key = `${key}_${outcome}`
  if (!te(key)) return [who, entry.kind, text].filter(Boolean).join(' · ')
  const line = t(key, { who, peer, text, ...figures(entry, t, te) }).replace(/[\s：:]+$/u, '')
  // Of a landing: what landed outside the project's directory was not asked about; what was not
  // carried over stays in the worktree. No other kind says either.
  const told = [line]
  for (const [field, words] of [['outside', 'power.activity.landedOutside'], ['skipped', 'power.activity.landedSkipped']] as const) {
    const files = entry.detail?.[field]
    if (Array.isArray(files) && files.length) told.push(t(words, { count: files.length }))
  }
  return told.join(' ')
}

// Which field of its `detail` tells the words of an entry apart; `outcome` for the others.
const VARIANT_OF: Record<string, string> = {
  leader_derived: 'reason', not_landed: 'reason', inspected: 'verdict', landed: 'by_user', landing_conflict: 'by_user',
}

/** Return what the words of an entry about worktrees and teams tell besides who: how many files, lines, members. */
function figures(entry: TimelineEntry, t: Translate, te: Exists): Record<string, unknown> {
  const detail = entry.detail ?? {}
  const number = (value: unknown) => (typeof value === 'number' && Number.isFinite(value) ? value : 0)
  const list = (value: unknown): unknown[] => (Array.isArray(value) ? value : [])
  const members = list(detail.members).filter((item): item is { name?: unknown; preset?: unknown } => !!item && typeof item === 'object')
  // A kind of familiar by the name the page has for it; a template of the user's by its own.
  const kind = (value: unknown) => {
    const preset = typeof value === 'string' ? value : ''
    return preset && te(`power.home.presets.${preset}`) ? t(`power.home.presets.${preset}`) : preset
  }
  return {
    // Of a familiar that was made another kind: which it was, and which it is.
    from: kind(detail.from),
    to: kind(detail.to),
    files: list(detail.files).length + number(detail.more),
    added: number(detail.lines_added),
    deleted: number(detail.lines_deleted),
    conflicts: list(detail.conflicts).length,
    round: number(detail.round),
    // Of a team, how many and what kinds; of a reminder, how many it had.
    count: entry.kind === 'team_formed' ? members.length : number(detail.members),
    names: members
      .map(item => {
        const preset = typeof item.preset === 'string' ? item.preset : ''
        const named = `power.home.presets.${preset}`
        return te(named) ? t(named) : typeof item.name === 'string' ? item.name : preset
      })
      .filter(Boolean)
      .join(' · '),
  }
}

/** Return a time of day for the list: hours and minutes, with seconds when `seconds` is set. */
export function clockTime(at: number, seconds = false): string {
  const date = new Date(at * 1000)
  const pad = (value: number) => String(value).padStart(2, '0')
  const base = `${pad(date.getHours())}:${pad(date.getMinutes())}`
  return seconds ? `${base}:${pad(date.getSeconds())}` : base
}
