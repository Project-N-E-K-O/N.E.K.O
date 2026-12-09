/**
 * The list a leader shares with its team, worked out for the components that show it.
 *
 * The list (`getTeamTasks`) is the leader's `tasks.json` as it stands now: the host keeps no
 * earlier state of it, so a page never shows it as how it stood at a moment of the past. Only
 * the components that are loaded when the list is opened use this module.
 */
import type { BoardCard, TeamTask, TeamTaskList } from '@/api/console'

const text = (value: unknown) => (typeof value === 'string' ? value : '')
const ids = (value: unknown) => (Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string' && item !== '') : [])

/** Return the list as the page can show it: what is not a task of the expected shape is left out. */
export function tasksOf(answer: unknown): TeamTaskList {
  const raw = (answer ?? {}) as Partial<Record<keyof TeamTaskList, unknown>>
  const tasks = (Array.isArray(raw.tasks) ? raw.tasks : [])
    .filter((item): item is Record<string, unknown> => !!item && typeof item === 'object' && typeof item.id === 'string' && typeof item.subject === 'string')
    .map((item): TeamTask => ({
      id: item.id as string,
      subject: item.subject as string,
      status: text(item.status) || 'pending',
      owner: text(item.owner),
      blocked_by: ids(item.blocked_by),
      blocks: ids(item.blocks),
      description: text(item.description),
      description_cut: item.description_cut === true,
    }))
  const more = typeof raw.more === 'number' && Number.isFinite(raw.more) && raw.more > 0 ? raw.more : 0
  const updated = typeof raw.updated_at === 'number' && Number.isFinite(raw.updated_at) ? raw.updated_at : null
  return { tasks, more, updated_at: updated }
}

/** Return the ids of the tasks a task still waits for: those it is blocked by that are not completed (and are on the list). */
export function openBlockers(task: TeamTask, tasks: TeamTask[]): string[] {
  const byId = new Map(tasks.map(item => [item.id, item]))
  return task.blocked_by.filter(id => byId.has(id) && byId.get(id)!.status !== 'completed')
}

/** Return how many tasks there are, and how many of them are being done and are done. */
export function tally(tasks: TeamTask[]): { count: number; doing: number; done: number } {
  return {
    count: tasks.length,
    doing: tasks.filter(task => task.status === 'in_progress').length,
    done: tasks.filter(task => task.status === 'completed').length,
  }
}

/** Return the tasks a member took, by the name the leader gave it. */
export function tasksOwnedBy(name: string, tasks: TeamTask[]): TeamTask[] {
  return name ? tasks.filter(task => task.owner === name) : []
}

/**
 * Return the card of the member that owns a task: one the leader started, named as the host
 * names those (`<leader's name>/<the name the leader gave it>`).
 */
export function ownerCard(owner: string, leader: Pick<BoardCard, 'id' | 'name'> | undefined, cards: BoardCard[]): BoardCard | undefined {
  if (!owner || !leader) return undefined
  return cards.find(card => card.parent === leader.id && card.name === `${leader.name}/${owner}`)
}
