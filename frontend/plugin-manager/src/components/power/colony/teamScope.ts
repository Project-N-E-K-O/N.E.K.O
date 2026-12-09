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

/** A team as the list of what happened tells its lines apart: its commissions, and when each of its sessions was at one. */
export interface TeamScope {
  commissions: Set<string>
  /** By session: from the first line of a commission of the team in it to the line that ended that commission (or on). */
  spans: Map<string, Array<{ from: number; to: number }>>
}

// What takes a commission that ended up again.
const TAKEN_UP = new Set(['started', 'queued'])

/** Return the team formed for `commission` (`teamCommissions`), with when each of its sessions was at one of its commissions. */
export function teamScope(entries: TimelineEntry[], commission: string): TeamScope {
  const commissions = teamCommissions(entries, commission)
  // The stretch each session is at a commission of the team now, by commission and session: from its first line
  // there to the line that ended it. Taken up again later (started or queued anew), another stretch begins; what
  // is only recorded against it once it ended (dismissed, recalled) does not.
  const open = new Map<string, { from: number; to: number }>()
  const ended = new Set<string>()
  const spans = new Map<string, Array<{ from: number; to: number }>>()
  for (const entry of entries) {
    const at = entry.commission_id
    const session = entry.session_id
    if (!at || !session || !commissions.has(at)) continue
    const key = `${at}|${session}`
    let span = open.get(key)
    if (!span) {
      if (ended.has(key) && !TAKEN_UP.has(entry.kind)) continue
      ended.delete(key)
      span = { from: entry.at, to: Infinity }
      open.set(key, span)
      spans.set(session, [...(spans.get(session) ?? []), span])
    }
    if (entry.kind === 'ended') {
      span.to = entry.at
      open.delete(key)
      ended.add(key)
    }
  }
  return { commissions, spans }
}

/**
 * Return whether an entry is of a team: what one of its commissions did, or what was said to one.
 *
 * A note is told of when it is written, and read by the page then: one to a session that had not
 * taken it in yet names no commission of the one it was written to (and is not read again once it
 * is). Such a note is the team's when it was written to one of the team's sessions while that one
 * was at a commission of the team.
 */
export function ofTeam(entry: TimelineEntry, scope: TeamScope): boolean {
  if (entry.commission_id && scope.commissions.has(entry.commission_id)) return true
  const peer = entry.peer
  if (peer?.type !== 'session') return false
  if (peer.commission_id) return scope.commissions.has(peer.commission_id)
  return !!peer.session_id && (scope.spans.get(peer.session_id) ?? []).some(span => entry.at >= span.from && entry.at <= span.to)
}
