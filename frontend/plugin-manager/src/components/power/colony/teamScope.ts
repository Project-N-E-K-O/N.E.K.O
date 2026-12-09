/**
 * The teams the timeline tells of, for the list of what happened (`ActivityFeed`).
 *
 * A team is told by the commission its leader formed it for (`team_formed`); its members by the
 * commissions they were started with. The board's `team` of a leader is the same commission while
 * the leader is at it. Kept apart from what the list a team shares needs (`teamTasks.ts`): this
 * much is on the first screen, that comes when the list is opened.
 */
import type { TimelineEntry } from '@/api/console'

/** A member of a team as the entry that tells the team was formed has it. */
export interface TeamMember {
  /** The name the leader gave it: what the list names as the owner of what it took. */
  name: string
  preset: string
  commission_id: string | null
  /** Whether it changes files (in a worktree of its own). */
  writes: boolean
}

const text = (value: unknown) => (typeof value === 'string' ? value : '')

/** Return the members an entry that formed a team names; none for any other entry. */
export function membersOf(entry: TimelineEntry): TeamMember[] {
  if (entry.kind !== 'team_formed' || !Array.isArray(entry.detail?.members)) return []
  return (entry.detail.members as unknown[])
    .filter((item): item is Record<string, unknown> => !!item && typeof item === 'object')
    .map(item => ({
      name: text(item.name),
      preset: text(item.preset),
      commission_id: typeof item.commission_id === 'string' && item.commission_id ? item.commission_id : null,
      writes: item.writes === true,
    }))
}

/**
 * Return the commissions of the team formed for `commission`: that one, the leader's, and those
 * of the members every entry that formed a team for it names (a leader may form more than one).
 */
export function teamCommissions(entries: TimelineEntry[], commission: string): Set<string> {
  const found = new Set([commission])
  for (const entry of entries) {
    if (entry.kind !== 'team_formed' || entry.commission_id !== commission) continue
    for (const member of membersOf(entry)) if (member.commission_id) found.add(member.commission_id)
  }
  return found
}

/** Return whether an entry is of a team: what one of its commissions did, or what was said to one. */
export function ofTeam(entry: TimelineEntry, commissions: Set<string>): boolean {
  if (entry.commission_id && commissions.has(entry.commission_id)) return true
  return entry.peer?.type === 'session' && !!entry.peer.commission_id && commissions.has(entry.peer.commission_id)
}
