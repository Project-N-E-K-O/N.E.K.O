/** How far a familiar is with what it has in hand, put together out of the entries of its turns. */
import type { Journal, TurnHold } from '../journal/journal'
import { filesOf } from '../journal/turns'
import type { Artifact, FileChange, JournalEntry, PlanEntry } from '../journal/types'

export interface TaskView {
  /** What it was told first, whole. */
  told: string
  /** Its own list, as it stands now. Empty where it wrote none. */
  steps: PlanEntry['steps']
  /** How often it did something: calls of its tools, not its thoughts. */
  acts: number
  from: number | null
  /** Null while it goes on. */
  to: number | null
  files: FileChange[]
  /** What was changed in each file, piece by piece, the oldest first. */
  patches: Map<string, string[]>
  made: Artifact[]
}

const turnsOf = (journal: Journal, commission: string) => journal.turns.value.filter((turn) => (turn.outline.value?.commission ?? turn.view.value.commission) === commission)

/** Have all of it read: the stream reads only the turns that come near the screen. */
export function readTask(journal: Journal, commission: string): void {
  for (const turn of turnsOf(journal, commission)) if (!turn.loaded.value && !turn.failed.value) void journal.ensure(turn.id)
}

const actsOf = (turn: TurnHold) => {
  const outline = turn.outline.value
  // One that was not read yet is counted by its line in the table of contents.
  return turn.loaded.value || !outline ? turn.entries.value.filter((entry) => entry.type === 'tool').length : outline.steps - (outline.kinds.thinking ?? 0)
}
export function taskOf(journal: Journal, commission: string): TaskView | null {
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
    told: briefs[0]?.text.trim() ?? '',
    steps: entries.filter((entry): entry is PlanEntry => entry.type === 'plan').pop()?.steps ?? [],
    acts: turns.reduce((sum, turn) => sum + actsOf(turn), 0),
    from: views[0]!.at || null,
    to: last.endedAt,
    files: filesOf(entries),
    patches,
    // Also what it handed over along the way, which the end of a turn does not list.
    made: entries.flatMap((entry) => (entry.type === 'report' ? entry.artifacts : [])),
  }
}
/** Lines added and taken away in all of them; null where that is not known of any. */
export function linesOf(files: readonly FileChange[]): { added: number; deleted: number } | null {
  if (!files.some((file) => file.added !== null || file.deleted !== null)) return null
  return { added: files.reduce((sum, file) => sum + (file.added ?? 0), 0), deleted: files.reduce((sum, file) => sum + (file.deleted ?? 0), 0) }
}
/** Which steps there is room for: those around the one it is at. The rest is counted. */
export function stepsShown(steps: TaskView['steps'], room: number): { shown: TaskView['steps']; more: number } {
  if (steps.length <= room) return { shown: steps, more: 0 }
  const at = steps.findIndex((step) => step.status !== 'completed')
  const from = Math.min(Math.max(0, (at < 0 ? steps.length : at) - 2), steps.length - room)
  return { shown: steps.slice(from, from + room), more: steps.length - room }
}
