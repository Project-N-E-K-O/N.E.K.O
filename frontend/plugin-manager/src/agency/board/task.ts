/** How far a familiar is with what it has in hand, put together out of the entries of its turns. */
import type { Journal, TurnHold } from '../journal/journal'
import { filesOf } from '../journal/turns'
import type { Artifact, FileChange, JournalEntry, PlanEntry, ToolEntry, TurnEntry } from '../journal/types'

type StepStatus = PlanEntry['steps'][number]['status']
type Bounds = Pick<TurnEntry, 'type' | 'at' | 'ended_at'>
/** Where in the conversation something was done. */
export interface Place { turn: string; entry: string }
export interface TaskStep {
  text: string
  status: StepStatus
  /** How long it was at it, all stretches that are over together. Null: none is. */
  seconds: number | null
  /** Since when it is at it now; null where it is not. */
  since: number | null
  /** What it did meanwhile. */
  did: ToolEntry[]
  /** Where it began with it. */
  place: Place | null
}
/** Its list as it was before it wrote another one: a step that is not in the next one was dropped. */
export interface PastPlan { until: number; steps: { text: string; status: StepStatus; dropped: boolean }[] }
export interface TaskPlan {
  steps: TaskStep[]
  /** What it did before it had a list. */
  before: ToolEntry[]
  /** The oldest first. */
  past: PastPlan[]
}

export interface TaskView {
  /** What it was told first, whole. */
  told: string
  /** Its own list, as it stands now. Empty where it wrote none. */
  steps: TaskStep[]
  before: ToolEntry[]
  past: PastPlan[]
  /** How often it did something: calls of its tools, not its thoughts. */
  acts: number
  from: number | null
  /** Null while it goes on. */
  to: number | null
  files: FileChange[]
  /** What was changed in each file, piece by piece, the oldest first. */
  patches: Map<string, string[]>
  made: readonly Artifact[]
  /** The row of the report that came with; 0 where nothing was handed over. */
  madeAt: number
}

const turnsOf = (journal: Journal, commission: string) => journal.turns.value.filter((turn) => (turn.outline.value?.commission ?? turn.view.value.commission) === commission)

/**
 * Have all of it read, which the files it changed and the time each step took are put together of: the stream reads only the
 * turns that come near the screen. One at a time, the latest first; run in an effect, it goes on to the next with each that is here.
 */
export function readTask(journal: Journal, commission: string): void {
  const next = turnsOf(journal, commission).reverse().find((turn) => !turn.loaded.value && !turn.failed.value)
  if (next) void journal.ensure(next.id)
}

const actsOf = (turn: TurnHold) => {
  const outline = turn.outline.value
  if (turn.loaded.value || !outline) return turn.entries.value.filter((entry) => entry.type === 'tool' && entry.tool_kind !== 'todo' && entry.tool_kind !== 'ask').length
  // One that was not read yet is counted by its line in the table of contents, which has more in it than what it did.
  return outline.steps - (outline.kinds.thinking ?? 0) - (outline.kinds.todo ?? 0) - (outline.kinds.ask ?? 0)
}
/** The one it is at: the one it says so of; of those of which it says nothing, the first that is not done. */
const indexOf = (steps: readonly { status: StepStatus }[]) => {
  const said = steps.findIndex((step) => step.status === 'in_progress')
  return said < 0 ? steps.findIndex((step) => step.status !== 'completed') : said
}
const atOf = (steps: PlanEntry['steps']) => steps[indexOf(steps)]?.text ?? null
/**
 * Its list, and what was done in each step of it. A familiar writes its list anew whenever something in it changes, so
 * what lies between two of them belongs to the step it was at then. A step is known by its words: it has nothing else.
 */
export function planOf(entries: readonly (JournalEntry | Bounds)[]): TaskPlan {
  const steps = new Map<string, TaskStep>()
  const before: ToolEntry[] = []
  const past: PastPlan[] = []
  let list: PlanEntry['steps'] = []
  let at: string | null = null
  let over: number | null = null
  const pause = (when: number) => {
    const step = at === null ? null : steps.get(at)
    if (step?.since == null) return
    step.seconds = (step.seconds ?? 0) + Math.max(0, when - step.since)
    step.since = null
  }
  for (const entry of entries) {
    if (entry.type === 'tool' && entry.tool_kind !== 'todo') {
      const step = at === null ? null : steps.get(at)
      if (!step) {
        if (!list.length) before.push(entry)
        continue
      }
      step.did.push(entry)
      if (step.did.length === 1 && entry.turn) step.place = { turn: entry.turn, entry: entry.id }
    } else if (entry.type === 'plan') {
      const kept = new Set(entry.steps.map((step) => step.text))
      const same = list.length === entry.steps.length && list.every((step) => kept.has(step.text))
      if (list.length && !same) past.push({ until: entry.at, steps: list.map((step) => ({ ...step, dropped: !kept.has(step.text) })) })
      list = entry.steps
      for (const { text } of list) if (!steps.has(text)) steps.set(text, { text, status: 'pending', seconds: null, since: null, did: [], place: null })
      const next = atOf(list)
      if (next !== at) {
        pause(entry.at)
        at = next
        const step = at === null ? null : steps.get(at)!
        if (step) {
          step.since = entry.at
          step.place ??= entry.turn ? { turn: entry.turn, entry: entry.id } : null
        }
      }
    } else if (entry.type === 'turn') {
      // What lies between two turns is nobody's time.
      if (over !== null) pause(over)
      const step = at === null ? null : steps.get(at)
      if (step) step.since = entry.at
      over = entry.ended_at
    }
  }
  if (over !== null) pause(over)
  return { steps: list.map(({ text, status }) => ({ ...steps.get(text)!, status })), before, past }
}
/** The entries of a turn, with when it began and ended before them, also where only the end of it was read yet. */
function boundOf(turn: TurnHold): readonly (JournalEntry | Bounds)[] {
  const outline = turn.outline.value
  const entries = turn.entries.value
  return outline && !entries.some((entry) => entry.type === 'turn') ? [{ type: 'turn', at: outline.at, ended_at: outline.ended_at }, ...entries] : entries
}
/** `made`: what it handed over (`useMade`). */
export function taskOf(journal: Journal, commission: string, made: readonly Artifact[] = []): TaskView | null {
  const turns = turnsOf(journal, commission)
  if (!turns.length) return null
  const entries: JournalEntry[] = turns.flatMap((turn) => turn.entries.value)
  const briefs = turns.flatMap((turn) => turn.view.value.briefs)
  const patches = new Map<string, string[]>()
  for (const entry of entries) {
    if (entry.type !== 'tool' || entry.state !== 'ok') continue
    for (const file of entry.files ?? []) if (file.patch) patches.set(file.path, [...(patches.get(file.path) ?? []), file.patch])
  }
  const views = turns.map((turn) => turn.view.value)
  const last = views[views.length - 1]!
  return {
    told: (briefs.find((brief) => brief.given) ?? briefs[0])?.text.trim() ?? '',
    ...planOf(turns.flatMap(boundOf)),
    acts: turns.reduce((sum, turn) => sum + actsOf(turn), 0),
    from: views[0]!.at || null,
    to: last.endedAt,
    files: filesOf(entries),
    patches,
    made,
    madeAt: made.length ? handedOverAt(entries) : 0,
  }
}
/** Where it said that it was done, or, of one that did not yet, where it last said anything of it. */
function handedOverAt(entries: readonly JournalEntry[]): number {
  const reports = entries.filter((entry) => entry.type === 'report')
  return (reports.filter((report) => report.status === 'done').pop() ?? reports.pop())?.cursor ?? 0
}
/** Lines added and taken away in all of them; null where that is not known of any. */
export function linesOf(files: readonly FileChange[]): { added: number; deleted: number } | null {
  if (!files.some((file) => file.added !== null || file.deleted !== null)) return null
  return { added: files.reduce((sum, file) => sum + (file.added ?? 0), 0), deleted: files.reduce((sum, file) => sum + (file.deleted ?? 0), 0) }
}
/** Which steps there is room for: those around the one it is at. The rest is counted. */
export function stepsShown<Step extends { status: StepStatus }>(steps: readonly Step[], room: number): { shown: readonly Step[]; more: number } {
  if (steps.length <= room) return { shown: steps, more: 0 }
  const at = indexOf(steps)
  const from = Math.min(Math.max(0, (at < 0 ? steps.length : at) - 2), steps.length - room)
  return { shown: steps.slice(from, from + room), more: steps.length - room }
}
