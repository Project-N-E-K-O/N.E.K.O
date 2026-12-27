/**
 * A turn as it is drawn, made out of its entries: what it was told, the process (what lies between
 * two replies, gathered into one line), the replies, and what is listed at its end.
 */
import type {
  Artifact, AskEntry, BriefEntry, BriefFrom, CompactedEntry, FileChange, JournalEntry, NoticeEntry, PlanEntry,
  ReportEntry, ThinkingEntry, ToolEntry, ToolKind, TurnEnd, TurnEntry, TurnOutline,
} from './types'

/** What a step of a process can be. */
export type StepEntry = ThinkingEntry | ToolEntry | PlanEntry | AskEntry | NoticeEntry | ReportEntry
export type CountedKind = ToolKind | 'thinking'

export interface ProcessBlock { kind: 'process'; id: string; steps: StepEntry[] }
/** `also`: the entries that go on with it, where it was written down in parts. */
export interface ReplyBlock { kind: 'reply'; id: string; text: string; draft: boolean; also?: string[] }
export interface BriefBlock { kind: 'brief'; id: string; entry: BriefEntry }
/** Whose turn it is to speak again, after somebody said something in the middle. */
export interface WhoBlock { kind: 'who'; id: string; at: number }
export interface LineBlock { kind: 'line'; id: string; entry: NoticeEntry | CompactedEntry }
export type TurnPiece = ProcessBlock | ReplyBlock | BriefBlock | LineBlock | WhoBlock

export interface TurnView {
  id: string
  commission: string | null
  at: number
  endedAt: number | null
  end: TurnEnd | null
  reason: string
  /** Why, by its code, where the page has words of its own for it. */
  code: string
  /** The sign-in it was stopped by, where that is why. */
  account: { id: string; name: string } | null
  resets_at: number | null
  /** What it was told before it began. */
  briefs: BriefEntry[]
  pieces: TurnPiece[]
  /** A request to its service did not go through, whyever, and it tries again by itself. */
  retrying: boolean
  files: FileChange[]
  artifacts: Artifact[]
  /** False: only its line in the table of contents is known yet. */
  loaded: boolean
  outline: TurnOutline | null
}

/** What is being written, as it was heard in one go: all of it before its entry is there, what follows the entry afterwards. Where a piece was missed, what comes after it is one of its own. */
export interface Draft {
  id: string
  type: 'reply' | 'thinking' | 'tool'
  text: string
  /** How much of the entry's text there is before it. */
  from: number
  at: number
}

const isStep = (entry: JournalEntry): boolean =>
  entry.type === 'thinking' || entry.type === 'tool' || entry.type === 'plan' || entry.type === 'ask'
  || (entry.type === 'notice' && entry.level === 'error')
  // How it stands, said along the way. What it says at the end is among what it said (`turnView`).
  || (entry.type === 'report' && entry.status === 'progress')

/** What was changed in one turn: each file once, with everything that was added and taken away. */
export function filesOf(entries: readonly JournalEntry[]): FileChange[] {
  const byPath = new Map<string, FileChange>()
  /** Whether each was there before the turn. */
  const before = new Map<string, boolean>()
  for (const entry of entries) {
    if (entry.type !== 'tool' || entry.state !== 'ok') continue
    for (const file of entry.files ?? []) {
      const had = byPath.get(file.path)
      if (!had) {
        byPath.set(file.path, { ...file, patch: null })
        before.set(file.path, file.status !== 'added')
      }
      else {
        had.added = had.added === null && file.added === null ? null : (had.added ?? 0) + (file.added ?? 0)
        had.deleted = had.deleted === null && file.deleted === null ? null : (had.deleted ?? 0) + (file.deleted ?? 0)
        // New in this turn stays new, whatever was changed in it afterwards. Gone is gone, unless it was made again.
        if (file.status === 'deleted') had.status = 'deleted'
        else if (had.status === 'deleted') had.status = before.get(file.path) ? 'modified' : 'added'
      }
    }
  }
  return [...byPath.values()]
}

/**
 * What it began last itself, whatever it was told meanwhile, and whatever a notice says: one of its own (that it tries another way,
 * say) no more tells that it got through to its service than one of the house. By where it begins, not by how new it is: a call from
 * before that gives more, or ends, goes on without that service.
 */
const NOT_ITS_OWN = new Set<JournalEntry['type']>(['turn', 'brief', 'notice'])
const lastOwn = (entries: readonly JournalEntry[]) => entries.filter((entry) => !NOT_ITS_OWN.has(entry.type)).pop()

/** Put the entries of one turn (oldest first) and what is being written together as they are drawn. */
export function turnView(id: string, entries: readonly JournalEntry[], drafts: readonly Draft[], outline: TurnOutline | null, loaded: boolean): TurnView {
  const head = entries.find((entry): entry is TurnEntry => entry.type === 'turn') ?? null
  const briefs: BriefEntry[] = []
  const pieces: TurnPiece[] = []
  let began = false
  const end = head ? head.end : outline?.end ?? null
  // What it reported last, where it said nothing itself after that: it is what it said. Not where its last words before it are the
  // same word for word. (The line of a session and the search go by this too: `reports_as_replies` of the host's `journal/entries.py`.)
  let reported: ReportEntry | null = null
  /** Where somebody spoke first after that, and whether the familiar was to be named anew there: it stands before that word. */
  let before: { at: number; named: boolean } | null = null
  let said = ''
  const spoke = (text: string) => {
    if (!text.trim()) return
    said = text.trim()
    reported = null
  }
  // Somebody spoke in between: what the familiar does next starts with its own name again.
  let interrupted = false
  const speaks = (id: string, at: number) => {
    if (interrupted) pieces.push({ kind: 'who', id: `who:${id}`, at })
    interrupted = false
  }
  const step = (entry: StepEntry) => {
    speaks(entry.id, entry.at)
    const last = pieces[pieces.length - 1]
    if (last?.kind === 'process') last.steps.push(entry)
    // Named after its first step: the group stays itself while it grows.
    else pieces.push({ kind: 'process', id: `process:${entry.id}`, steps: [entry] })
  }
  const reports: ReportEntry[] = []
  const written = new Map<string, Draft[]>()
  for (const draft of drafts) written.set(draft.id, [...(written.get(draft.id) ?? []), draft])
  for (const entry of entries) {
    if (entry.type === 'turn' || entry.type === 'retrying' || (entry.type === 'brief' && entry.gone)) continue
    if (entry.type === 'brief') {
      if (!began) briefs.push(entry)
      else {
        if (reported) before ??= { at: pieces.length, named: interrupted }
        pieces.push({ kind: 'brief', id: entry.id, entry })
        interrupted = true
      }
      continue
    }
    began = true
    if (entry.type === 'reply') {
      const more = written.get(entry.id)
      written.delete(entry.id)
      const text = joined(entry.text, entry.text.length, more)
      speaks(entry.id, entry.at)
      const last = pieces[pieces.length - 1]
      // Said in one go, though it was written down in parts.
      if (last?.kind === 'reply') {
        last.text += `\n\n${text}`
        last.also = [...(last.also ?? []), entry.id]
        last.draft ||= Boolean(more)
      }
      else pieces.push({ kind: 'reply', id: entry.id, text, draft: Boolean(more) })
      spoke(text)
    } else if (isStep(entry)) {
      step(withDraft(entry as StepEntry, written))
    } else if (entry.type === 'report') {
      reports.push(entry)
      if (entry.text.trim()) {
        reported = said === entry.text.trim() ? null : entry
        before = null
      }
    } else if (entry.type === 'notice' || entry.type === 'compacted') {
      pieces.push({ kind: 'line', id: entry.id, entry })
    }
  }
  // Nothing of its own came after, written down or on the way: it is still at that.
  const retrying = lastOwn(entries)?.type === 'retrying' && !written.size
  // What is being written and has no entry yet comes last.
  for (const all of written.values()) {
    const draft = all[0]!
    const text = joined('', 0, all)
    if (draft.type === 'reply') {
      speaks(draft.id, draft.at)
      pieces.push({ kind: 'reply', id: draft.id, text, draft: true })
      spoke(text)
    } else if (draft.type === 'thinking') {
      step({ type: 'thinking', id: draft.id, cursor: Number.MAX_SAFE_INTEGER, rev: 0, at: draft.at, turn: id, commission: null, text, full: null, ended_at: null })
    }
  }
  // Only once it is over, and its run with it: until then it may still say it itself, as the agents of other makers do right after they reported.
  // (Whether that is so is said by the newer of its entry and its line in the table of contents.)
  const newer = head && head.rev > (outline?.rev ?? 0) ? head : outline ?? head
  const answer = end === null || newer?.running ? null : (reported as ReportEntry | null)
  if (answer) {
    const { at, named } = before as { at: number; named: boolean } | null ?? { at: pieces.length, named: interrupted }
    pieces.splice(at, 0, ...(named ? [{ kind: 'who' as const, id: `who:${answer.id}`, at: answer.at }] : []), { kind: 'reply', id: answer.id, text: answer.text, draft: false })
  }
  return {
    id,
    commission: head?.commission ?? entries[0]?.commission ?? outline?.commission ?? null,
    at: head?.at ?? outline?.at ?? entries[0]?.at ?? 0,
    endedAt: head ? head.ended_at : outline?.ended_at ?? null,
    end,
    reason: head?.reason ?? '',
    code: head?.code ?? '',
    account: head?.account ?? null,
    resets_at: head?.resets_at ?? null,
    briefs: briefs.length || loaded || !outline ? briefs : [briefFrom(outline)],
    pieces,
    retrying: retrying && end === null,
    files: filesOf(entries),
    artifacts: reports.flatMap((report) => report.artifacts),
    loaded,
    outline,
  }
}

/** What is there, which goes as far as `end`, and behind it what was written since. It says where something in between is not here. */
function joined(text: string, end: number, drafts: readonly Draft[] = []): string {
  for (const each of drafts) {
    text += (each.from > end ? `${text && '\n'}…\n` : '') + each.text
    end = each.from + each.text.length
  }
  return text
}

/** A call or a thought with what came of it since its row was written. */
function withDraft(entry: StepEntry, written: Map<string, Draft[]>): StepEntry {
  const more = written.get(entry.id)
  if (!more) return entry
  written.delete(entry.id)
  // Of a long thought the beginning is here; of what a tool gives, the end.
  if (entry.type === 'thinking') return { ...entry, text: joined(entry.text, entry.text.length, more) }
  if (entry.type === 'tool') return { ...entry, result: joined(entry.result, entry.result_size ?? entry.result_full?.size ?? entry.result.length, more) }
  return entry
}

function briefFrom(outline: TurnOutline): BriefEntry {
  return {
    type: 'brief', id: `outline:${outline.turn}`, cursor: outline.first, rev: outline.first, at: outline.at, turn: outline.turn,
    commission: outline.commission, from: outline.from as BriefFrom, human: outline.human, text: outline.brief,
  }
}

// -- the line a process is gathered into ---------------------------------------------------------

export interface Counted { kind: CountedKind; count: number }
/** How many kinds are named before the rest is "and more". */
const NAMED = 3
/** Of a file read twice, one file was read; of a command run twice, two were run; of a team, all were sent. */
const BY_SUBJECT = new Set<CountedKind>(['read', 'edit', 'write'])

export function countSteps(steps: readonly StepEntry[]): Counted[] {
  const subjects = new Map<CountedKind, Set<string>>()
  const count = new Map<CountedKind, number>()
  for (const entry of steps) {
    const kind: CountedKind | null = entry.type === 'thinking' ? 'thinking'
      : entry.type === 'tool' ? entry.tool_kind
        : entry.type === 'plan' ? 'todo'
          : entry.type === 'ask' ? 'ask' : null
    // A file that could not be changed was not.
    if (!kind || (entry.type === 'tool' && (kind === 'edit' || kind === 'write') && (entry.state === 'failed' || entry.state === 'denied'))) continue
    if (BY_SUBJECT.has(kind) && entry.type === 'tool') {
      const seen = subjects.get(kind) ?? new Set<string>()
      subjects.set(kind, seen.add(entry.subject || entry.id))
      count.set(kind, seen.size)
    } else count.set(kind, (count.get(kind) ?? 0) + (kind === 'agent' && entry.type === 'tool' ? Math.max(1, entry.children?.length ?? 0) : 1))
  }
  return [...count].map(([kind, number]) => ({ kind, count: number }))
}

/**
 * The kinds to name, the most first; of as many, the one that came first. Thinking is named only
 * where nothing else was done. `more`: others are left out.
 */
export function namedKinds(counted: readonly Counted[]): { named: Counted[]; more: boolean } {
  const acted = counted.filter((item) => item.kind !== 'thinking' && item.count > 0)
  const list = acted.length ? acted : counted.filter((item) => item.count > 0)
  const sorted = list.map((item, index) => ({ item, index })).sort((a, b) => b.item.count - a.item.count || a.index - b.index).map(({ item }) => item)
  return { named: sorted.slice(0, NAMED), more: sorted.length > NAMED }
}

export const countedOfOutline = (outline: TurnOutline): Counted[] =>
  Object.entries(outline.kinds).map(([kind, count]) => ({ kind: kind as CountedKind, count: count ?? 0 }))

/** From when to when a process went on: null for its end while one of its steps does. */
export function spanOf(steps: readonly StepEntry[]): { from: number; to: number | null } {
  const from = steps[0]?.at ?? 0
  let to = from
  for (const entry of steps) {
    if ((entry.type === 'thinking' || entry.type === 'tool') && entry.ended_at === null) return { from, to: null }
    to = Math.max(to, (entry.type === 'thinking' || entry.type === 'tool' ? entry.ended_at : null) ?? entry.at)
  }
  return { from, to }
}
