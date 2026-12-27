/**
 * What the agency reads from the host: the sessions, what happened in one of them (its journal),
 * and what is pushed while a window is open.
 *
 * The design is `docs/design/nekopower-agency/03-session-journal-and-stream.md`. The host makes these
 * entries out of the ledger's rows as they are read; a page never sees a raw row, and goes by
 * `tool_kind`, never by a tool's name. An entry of a `type` that is not known here is passed over.
 *
 * Moments are seconds since the epoch. A cursor is where a row stands in the ledger (its `rowid`):
 * later is larger, in one session and across all.
 */
import type { BoardAsk } from '@/api/console'
import type { OutsideEvent, OutsideRow } from '../outside/types'

// -- sessions ---------------------------------------------------------------------------------

/** The host works it out; the page only picks which of several things to show (`sessions/status.ts`). */
export type SessionState = 'waiting_user' | 'working' | 'compacting' | 'idle' | 'asleep'

/** Where it is a sign-in that stands in the way (`code` begins with `account_`): which, and when there is something left of it again. */
export interface AccountStop { account?: { id: string; name: string } | null; resets_at?: number | null }
export interface SessionCommission {
  id: string
  title: string
  /** As the ledger has it: `queued`, `working`, `waiting_user`, `done`, `blocked`, `failed`, `cancelled`; or `resting`. */
  status: string
  /** Which run of it this is: another once it was taken up again after it had ended. A stop that says it stops that one and no other. */
  run?: number | null
  /** The ledger's row with which its status came to be what it is: of the same series as `rev`, and as the `cursor` of a list. */
  status_rev?: number
  /** What it changed waits to be decided on, or as a pull request. (`tree` of the row may be of one before it.) */
  left_changes?: boolean
  started_at: number | null
  /** It names a kind of familiar that cannot be started: the kind, and why. Null otherwise. Of an account (`account_…`), whether the house can take it over is said by `builtin`. */
  stuck_on_runtime?: ({ wanted: string; code?: string | null; reason: string; builtin?: boolean } & AccountStop) | null
  /** The user handed it over in this window: she does not say that it is over. */
  by_user?: boolean
}

export interface SessionRow {
  id: string
  /** The ledger's row this row is as new as: of two of the same session the one with the larger counts. Whatever changes in it, it goes up. */
  rev: number
  name: string
  /** Which kind of familiar it is: the name of its runtime (`builtin`, `dsh`, ...). */
  runtime: string
  /** The sign-in it works with, where its kind has such; `gone` once that was taken away, `key` where it is a key that was given. */
  account?: { id: string; name: string; gone?: boolean; key?: boolean } | null
  /** What it does (its preset), and which figure that is drawn as. */
  preset: string
  avatar: string
  label: string
  title: string
  leader: boolean
  /** It goes on in a session the user has in another program, which has what is said here as well. */
  outside?: boolean
  project: string | null
  parent_id: string | null
  forked_from: string | null
  /** A familiar of its own. Those another sent out, and copies, are in the list for a while only. */
  lasts: boolean
  lanlan_name: string | null
  state: SessionState
  /** How many it started that are still at work. */
  subagents_running: number
  /** Something ended since the user last looked. */
  unread: boolean
  /** The last thing that ended did not get done, or got stuck, and the user has not looked since. */
  last_failed: boolean
  /** What it changed waits to be merged. */
  unlanded: boolean
  /** The copy of the project it worked in, where that is still there for the user to see to: held back or not merged, waiting for its pull request, or kept. */
  tree: 'held' | 'unlanded' | 'pr_open' | 'kept' | null
  /** Since when the user wants it at the top of the list. One that was put away for being out of use for long is there as well. */
  pinned_at?: number | null
  archived: boolean
  last_active_at: number
  /** What it is at in a few words, or the beginning of the last thing it said. */
  doing: string
  /** What it has in hand; the last one it had when it has nothing. */
  commission: SessionCommission | null
  /** The question it waits on, and how many more wait behind that one. */
  ask: BoardAsk | null
  asks_behind: number
  workdir: string | null
  model: string | null
  /** The end of its journal, and how far the user has read. */
  cursor: number
  read_cursor: number
}

/** `cursor`: the ledger's last row when it was read. A session that is not in it and is newer than that was not left out. */
export interface SessionList { sessions: SessionRow[]; next: number | null; cursor: number }

// -- what was said, looked through ------------------------------------------------------------

/** A place where the words that were looked for were said: an entry of the journal, with the part of it they are in. */
export interface FoundPlace {
  commission: string
  entry: string
  turn: string | null
  cursor: number
  at: number
  what: 'brief' | 'answer' | 'reply'
  /** Who said it; empty for the familiar itself. */
  from: BriefFrom | ''
  pieces: { text: string; found: boolean }[]
}
/** A session it was said in. `who`: what it is drawn by. Null for one of another program in which nothing was said here yet: `theirs` is its row then. */
export interface FoundSession {
  session: string
  /** In how many entries; `places` are the latest of them. */
  total: number
  places: FoundPlace[]
  who: (Pick<SessionRow, 'id' | 'name' | 'preset' | 'avatar' | 'runtime' | 'project' | 'archived'> & { outside: boolean }) | null
  theirs: OutsideRow | null
}
/** `next`: where to go on, in the sessions, or in the places of the one that was asked for alone. `whole`: all that is on record was looked through. Asked again otherwise, there may be more. */
export interface FoundList { found: FoundSession[]; next: number | null; whole: boolean }

// -- the journal ------------------------------------------------------------------------------

export type ToolKind =
  | 'read' | 'search' | 'edit' | 'write' | 'shell' | 'web' | 'plugin' | 'agent' | 'ask' | 'todo' | 'other'
export type ToolState = 'running' | 'ok' | 'failed' | 'denied' | 'interrupted'
/** How a turn ended. Null while it goes on. */
export type TurnEnd = 'done' | 'stopped' | 'failed' | 'blocked' | 'closed'
/** Who put something to a familiar. */
export type BriefFrom = 'user' | 'character' | 'familiar' | 'schedule' | 'host'

/** Where the whole of something cut short is read (`GET …/journal/content`): never a path. */
export interface FullRef {
  commission: string
  seq: number
  field: string
  /** How long the whole is, in characters. */
  size: number
}

interface EntryBase {
  /** Stays the same while the entry grows or is finished: an entry with an id already there takes its place. */
  id: string
  /** The row it begins with. */
  cursor: number
  /** The latest row that went into it: how new this state of it is. The same as `cursor` until something changes in it. */
  rev: number
  at: number
  /** The turn it belongs to; null for what happened between turns. */
  turn: string | null
  commission: string | null
}

export interface TurnUsage { requests: number; tokens: number }

export interface TurnEntry extends EntryBase, AccountStop {
  type: 'turn'
  ended_at: number | null
  end: TurnEnd | null
  /** Why it ended as it did, for one that was not done: what happened, in the user's language. */
  reason?: string
  /** The same by its code, where it has one (`trouble.why` of the words): the page says it in its own words then. */
  code?: string | null
  usage?: TurnUsage
  /** What it was for is over, as `end` says, and its run is at work still: it may have a word to say yet. */
  running?: boolean
}
export interface BriefEntry extends EntryBase {
  type: 'brief'
  from: BriefFrom
  /** Whether a person wrote it. */
  human: boolean
  /** Who, of a familiar: its name. */
  name?: string
  /** What the commission was given, not something said to it since. */
  given?: boolean
  /** The user said it to an earlier commission, which did not hear it, and it was told this one with what that was given: they said nothing just then. */
  earlier?: boolean
  /** Of such a one that is an answer: what was asked there. */
  asked?: string
  /** The user said it, and the familiar does not have it yet: it can be taken back. */
  unheard?: boolean
  /** The user said it, and what it was said to is over or stuck without its familiar having it. Gone on with, it is told it, and this is taken away. */
  unsaid?: boolean
  /** And nobody is to be told it any more, whatever goes on with this: the user had it do something else, say. */
  given_up?: boolean
  /** The user took it back. It is only told to a page that has it: nothing of it is shown. */
  gone?: boolean
  /** The number of the request of a page that it came with. */
  request?: string
  /** Of what a request handed over: the run of the commission that began with it, whichever is under way by now. */
  run?: number
  text: string
}
export interface ReplyEntry extends EntryBase { type: 'reply'; text: string }
export interface ThinkingEntry extends EntryBase {
  type: 'thinking'
  /** The beginning. */
  text: string
  full: FullRef | null
  ended_at: number | null
}

/** One file a call changed. `patch` is a unified diff, cut to a preview; null where none is known. */
export interface FileChange {
  path: string
  status: 'added' | 'modified' | 'deleted' | 'renamed'
  added: number | null
  deleted: number | null
  patch?: string | null
}

/** A familiar that was started by a call. No `session_id` where there is none to go to. */
export interface StartedFamiliar { session_id: string; name: string; preset: string; avatar: string; runtime: string; state: SessionState | 'done' | 'failed' }

export interface ToolEntry extends EntryBase {
  type: 'tool'
  call_id: string
  tool: string
  tool_kind: ToolKind
  state: ToolState
  ended_at: number | null
  /** The one thing it is about: the path, the command, the words looked for, the page, the plugin's entry. */
  subject: string
  /** What stands beside it: the directory a command ran in, a plugin's name. */
  detail?: string
  args: string
  args_full: FullRef | null
  /** Its output: the beginning, or of a command and of one still running the end. */
  result: string
  result_full: FullRef | null
  /** While it runs, how far its output has come in all, whole or not; null once it is over. */
  result_size: number | null
  exit_code?: number | null
  /** Lines read, or places found. */
  count?: number | null
  files?: FileChange[]
  /** Pages found by a search of the web. */
  links?: { title: string; url: string }[]
  /** The familiar it started. */
  child?: StartedFamiliar
  /** Of a call that starts several: all of them, `child` the first. */
  children?: StartedFamiliar[]
}

export interface PlanEntry extends EntryBase {
  type: 'plan'
  steps: { text: string; status: 'pending' | 'in_progress' | 'completed' }[]
}
export interface AskEntry extends EntryBase {
  type: 'ask'
  question_id: string
  kind: 'permission' | 'confirmation' | 'questions' | 'report'
  /** What it asks, for a person to read. */
  summary: string
  /** What it wants to do, as with a call. Where that is done to a path or is a command, `summary` is that and nothing else. */
  tool_kind?: ToolKind | null
  state: 'open' | 'answered' | 'withdrawn'
  /** Since when nobody waits for its answer; null while it is open. */
  ended_at: number | null
  /** The choice that was made (`once`, `deny`, ...), and the words of the answer. */
  choice?: string
  answer?: string
  /** Its familiar does not have the answer, and what asked is over or stuck; as with what the user said (`BriefEntry`). */
  unsaid?: boolean
  /** And nobody is to be told it any more, whatever goes on with this: the user had it do something else, say. */
  given_up?: boolean
}
export interface Artifact { id: string; name: string; mime: string; bytes: number }
export interface ReportEntry extends EntryBase {
  type: 'report'
  status: 'progress' | 'need_reply' | 'done' | 'blocked' | 'failed'
  text: string
  artifacts: Artifact[]
}
export interface CompactedEntry extends EntryBase {
  type: 'compacted'
  tokens_before: number | null
  summary: string
}
export interface NoticeEntry extends EntryBase {
  type: 'notice'
  /** `woken`, `usage_limit`, `model_fallback`, `runtime_fallback`, `runtime_changed`, `retry`, `not_on_record`, ...; its words are the page's. */
  code: string
  level: 'info' | 'warn' | 'error'
  /** What goes into the words: `attempt`, `model`, `runtime`, ... */
  params?: Record<string, string | number>
  /** As the other side said it. */
  detail?: string
}

/** A request to its service did not go through, and it tries again by itself: how it stands for as long as nothing of its own comes after this. */
export interface RetryingEntry extends EntryBase { type: 'retrying' }

export type JournalEntry =
  | TurnEntry | BriefEntry | ReplyEntry | ThinkingEntry | ToolEntry | PlanEntry
  | AskEntry | ReportEntry | CompactedEntry | NoticeEntry | RetryingEntry

/** One turn in the table of contents: enough to draw it before its entries are read. */
export interface TurnOutline {
  turn: string
  commission: string
  /** The rows it begins and ends with. */
  first: number
  last: number
  /** The latest of what its entries are at (`rev`). */
  rev: number
  at: number
  ended_at: number | null
  end: TurnEnd | null
  from: BriefFrom
  human: boolean
  /** The beginning of what it was told. */
  brief: string
  /** How many steps, and how many of each kind; `thinking` among them. */
  steps: number
  kinds: Partial<Record<ToolKind | 'thinking', number>>
  failed: number
  has_reply: boolean
  files_changed: number
  /** As of a turn (`TurnEntry`). */
  running?: boolean
}

/** `between`: what belongs to no turn (`turn` null), whole. */
/** How often it was written anew from its beginning: only that of another program is. What was read by another count is of before. */
export interface Counted { epoch?: number }
/** `cursor`: the ledger's last row when it was read. What is no newer than that and not in it is not of this session. */
export interface JournalOutline extends Counted { turns: TurnOutline[]; between: JournalEntry[]; cursor: number }
export interface JournalPage extends Counted {
  /** Oldest first. */
  entries: JournalEntry[]
  /** Passed as `before` for what is older; null at the beginning. */
  before: number | null
}
/**
 * What has a newer row than the one asked about, whether it is new or was changed: the oldest change first. Entries of
 * one `rev` are never on two pages: asked for what is newer than `next`, the host would leave out the rest of them.
 */
export interface JournalChanges extends Counted {
  entries: JournalEntry[]
  /** Passed as `since` for the rest; null where that is all. */
  next: number | null
}
export interface JournalText {
  text: string
  /** Passed as `offset` for what follows; null at the end. */
  next: number | null
  size: number
}

// -- what is pushed ---------------------------------------------------------------------------

/** The rows that changed, whole: one that was put away as well (`archived`). And those that are gone for good. */
export interface SessionsEvent { sessions: SessionRow[]; gone?: string[] }
export interface EntryEvent { session: string; entry: JournalEntry }
/**
 * Something not written down yet: the next piece of a reply, of a thought, of a tool's output.
 * `entry` is the id the entry will have, so that the finished one takes the draft's place.
 */
export interface DeltaEvent {
  session: string
  entry: string
  type: 'reply' | 'thinking' | 'tool'
  turn: string | null
  commission: string | null
  /** How much of the entry's text there is before this piece. */
  offset: number
  text: string
}
export interface AskEvent {
  session: string
  commission: string
  question_id: string
  state: 'open' | 'answered' | 'withdrawn'
  /** With `open`. */
  ask?: BoardAsk
  /** With `answered`. */
  choice?: string
}

export interface StreamEvents {
  sessions: SessionsEvent
  item: EntryEvent
  delta: DeltaEvent
  ask: AskEvent
  outside: OutsideEvent
  /** There is less in this session than there was (something belongs to another one now, or was taken back): it is read anew. */
  removed: { session: string }
  /** This connection missed something: what is shown is read anew. */
  gap: Record<string, never>
}

// -- what a kind of familiar can do (GET /console/runtimes, the first pull request's) ------------

export interface KindAbilities {
  owns_transcript: boolean
  per_session_model: boolean
  native_tools: boolean
  counts_requests: boolean
  redirect: boolean
  ephemeral_ask: boolean
  steer_mid_turn: boolean
  host_compacts: boolean
  images: boolean
  resume: boolean
  usage: 'full' | 'context' | 'none'
  asks_before: 'every_tool' | 'writes_and_commands' | 'none'
  model_route: 'host' | 'forwarded' | 'own'
  /** It was seen at work on a real computer. Of one that was not, what it asks before is only what its papers say. */
  tried?: boolean
}
export interface KindListing {
  name: string
  installed: boolean
  default: boolean
  capabilities: KindAbilities
  last_error: string | null
  /** How many sign-ins the user has in it; null for the kinds that go by the host's own models. */
  accounts?: { count: number; host?: { code: string | null } } | null
}
