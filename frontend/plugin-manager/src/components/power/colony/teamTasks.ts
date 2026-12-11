/**
 * The list a leader shares with its team, worked out for the components that show it.
 *
 * The list (`getTeamTasks`) is the leader's `tasks.json` as it stands now: the host keeps no
 * earlier state of it, so a page never shows it as how it stood at a moment of the past. Only
 * the components that are loaded when the list is opened use this module.
 *
 * The host puts a task on it for each member of a team as the team is formed, with whose part it
 * is (`metadata.team_member`, that member's commission). How the part stands (`team_state`, finer
 * than `status`, which is `completed` only once the part is through) and why it was not merged
 * (`team_reason`) are read from the ledger when the list is asked for, and go before `status`. The
 * list outlives a team while the leader's session stays open: a member's tasks are told by its
 * commission, never by a name alone.
 */
import type { BoardCard, TeamTask, TeamTaskList } from '@/api/console'

const text = (value: unknown) => (typeof value === 'string' ? value : '')
const ids = (value: unknown) => (Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string' && item !== '') : [])

/** Return the list as the page can show it: what is not a task of the expected shape is left out. */
export function tasksOf(answer: unknown): TeamTaskList {
  const raw = (answer ?? {}) as Partial<Record<keyof TeamTaskList, unknown>>
  const tasks = (Array.isArray(raw.tasks) ? raw.tasks : [])
    .filter((item): item is Record<string, unknown> => !!item && typeof item === 'object' && typeof item.id === 'string' && typeof item.subject === 'string')
    .map((item): TeamTask => {
      const kept = item.metadata && typeof item.metadata === 'object' ? item.metadata as Record<string, unknown> : {}
      const metadata: NonNullable<TeamTask['metadata']> = {}
      for (const key of ['team_member', 'team_state', 'team_reason'] as const) if (text(kept[key])) metadata[key] = kept[key] as string
      return {
        id: item.id as string,
        subject: item.subject as string,
        status: text(item.status) || 'pending',
        owner: text(item.owner),
        blocked_by: ids(item.blocked_by),
        blocks: ids(item.blocks),
        description: text(item.description),
        description_cut: item.description_cut === true,
        metadata,
      }
    })
  const more = typeof raw.more === 'number' && Number.isFinite(raw.more) && raw.more > 0 ? raw.more : 0
  const updated = typeof raw.updated_at === 'number' && Number.isFinite(raw.updated_at) ? raw.updated_at : null
  return { tasks, more, updated_at: updated, revision: text(raw.revision) || null }
}

/** How a task stands, as the page shows and counts it. */
export interface Standing {
  /** What it is called: a word of the list's own (`teamTasks.…`), or of the power pack where `power` is set. */
  word: string
  power?: boolean
  /** How it counts: being done, through, stopped short of through, or not begun. */
  kind: 'doing' | 'done' | 'stuck' | 'pending'
  tag: 'primary' | 'success' | 'warning' | 'danger' | 'info'
}

// How the host says a member's part stands. Handed back and not merged are said as the board says them of a
// worktree; the others in the words the list of what happened has for them.
const STATES: Record<string, Standing> = {
  working: { word: 'teamTasks.statuses.in_progress', kind: 'doing', tag: 'primary' },
  handed_back: { word: 'power.home.states.landing', power: true, kind: 'doing', tag: 'primary' },
  landed: { word: 'teamTasks.states.landed', kind: 'done', tag: 'success' },
  done: { word: 'teamTasks.statuses.completed', kind: 'done', tag: 'success' },
  not_landed: { word: 'power.home.states.unlanded', power: true, kind: 'stuck', tag: 'warning' },
  blocked: { word: 'teamTasks.states.blocked', kind: 'stuck', tag: 'warning' },
  failed: { word: 'teamTasks.states.failed', kind: 'stuck', tag: 'danger' },
  stopped: { word: 'teamTasks.states.stopped', kind: 'stuck', tag: 'info' },
}
const STATUSES: Record<string, Standing> = {
  pending: { word: 'teamTasks.statuses.pending', kind: 'pending', tag: 'info' },
  in_progress: { word: 'teamTasks.statuses.in_progress', kind: 'doing', tag: 'primary' },
  completed: { word: 'teamTasks.statuses.completed', kind: 'done', tag: 'success' },
}

/**
 * Return how a task stands: by what the host keeps of a member's part where it knows the state,
 * else by its status. A state or status this page has no words for is shown as it is, and counted
 * as not begun.
 */
export function standingOf(task: TeamTask): Standing {
  const state = task.metadata?.team_state
  if (state && Object.hasOwn(STATES, state)) return STATES[state]!
  if (Object.hasOwn(STATUSES, task.status)) return STATUSES[task.status]!
  return { word: '', kind: 'pending', tag: 'info' }
}

/** Return the ids of the tasks a task still waits for: those it is blocked by that are not through (and are on the list). */
export function openBlockers(task: TeamTask, tasks: TeamTask[]): string[] {
  const byId = new Map(tasks.map(item => [item.id, item]))
  return task.blocked_by.filter(id => byId.has(id) && standingOf(byId.get(id)!).kind !== 'done')
}

/** Return how many tasks there are, and how many of them are being done, are through, and stopped short of it. */
export function tally(tasks: TeamTask[]): { count: number; doing: number; done: number; stuck: number } {
  const kinds = tasks.map(task => standingOf(task).kind)
  return {
    count: tasks.length,
    doing: kinds.filter(kind => kind === 'doing').length,
    done: kinds.filter(kind => kind === 'done').length,
    stuck: kinds.filter(kind => kind === 'stuck').length,
  }
}

/**
 * Return the tasks of one member of a team: those the host keeps as that member's (by its commission).
 * A task the host keeps nothing of is the member's by the name the leader gave it, where `byName` allows:
 * only while the list is known to be that team's, since a name is given again to another team.
 */
export function tasksOfMember(member: { name: string; commission_id: string | null }, tasks: TeamTask[], byName: boolean): TeamTask[] {
  return tasks.filter(task => {
    const whose = task.metadata?.team_member
    if (whose) return whose === member.commission_id
    return byName && !!member.name && task.owner === member.name
  })
}

/**
 * Return the tasks of a team, its members' commissions given: the host's tasks of another team (one the
 * leader formed earlier, still on the list) are left out; tasks the host keeps nothing of stay. With no
 * member known, nothing is told apart.
 */
export function tasksOfTeam(tasks: TeamTask[], members: ReadonlySet<string>): TeamTask[] {
  if (!members.size) return tasks
  return tasks.filter(task => !task.metadata?.team_member || members.has(task.metadata.team_member))
}

/**
 * Return the card of the member that owns a task: the one at the member's commission where the host
 * keeps it; else one the leader started, named as the host names those (`<leader's name>/<the name
 * the leader gave it>`).
 */
export function ownerCard(task: Pick<TeamTask, 'owner' | 'metadata'>, leader: Pick<BoardCard, 'id' | 'name'> | undefined, cards: BoardCard[]): BoardCard | undefined {
  const whose = task.metadata?.team_member
  const at = whose ? cards.find(card => card.commission?.id === whose) : undefined
  if (at) return at
  if (!task.owner || !leader) return undefined
  return cards.find(card => card.parent === leader.id && card.name === `${leader.name}/${task.owner}`)
}
