/**
 * The session list, in groups: those that wait for the user first, then those the user pinned, then
 * each project (the one last moved in first), then those that belong to none. A group shows a few and says how many more
 * there are; those something is going on with are always among the few.
 */
import type { SessionRow } from '../journal/types'
import { isPressing, statusOf } from './status'

export interface SessionGroup {
  key: string
  kind: 'waiting' | 'pinned' | 'project' | 'loose' | 'archived'
  name: string
  rows: SessionRow[]
  /** Those left out, when it does not show all. */
  hidden: number
  total: number
}
export const SHOWN = 5
export const SHOWN_PRESSING = 12

const byRecent = (a: SessionRow, b: SessionRow) => b.last_active_at - a.last_active_at || a.name.localeCompare(b.name)

/** The few of a group: what is going on (up to twelve), and the rest of five filled with the latest. In the group's own order. */
export function shownOf(rows: readonly SessionRow[], current: string | null): SessionRow[] {
  const pressing = rows.filter((row) => isPressing(statusOf(row))).slice(0, SHOWN_PRESSING)
  // The one that is looked at is always there, however many are pressing.
  const chosen = new Set([...pressing, ...rows.filter((row) => row.id === current)])
  for (const row of rows) {
    if (chosen.size >= SHOWN) break
    chosen.add(row)
  }
  return rows.filter((row) => chosen.has(row))
}

/** Below whom one stands in a group, if that one is in it as well: whoever sent it out. One that was pinned itself has a place of its own among those. */
export const standsUnder = (row: SessionRow, kind: SessionGroup['kind']) => (kind === 'pinned' && row.pinned_at ? null : row.parent_id)

/** Those that were sent out stand below the one that sent them, where both are in the list. */
export function nested(rows: readonly SessionRow[], kind: SessionGroup['kind'] = 'loose'): SessionRow[] {
  const here = new Set(rows.map((row) => row.id))
  const above = (row: SessionRow) => { const id = standsUnder(row, kind); return id && here.has(id) ? id : null }
  const under = (parent: string | null): SessionRow[] => rows.filter((row) => above(row) === parent).flatMap((row) => [row, ...under(row.id)])
  return under(null)
}

export function groupSessions(sessions: readonly SessionRow[], options: {
  /** Those that stay among the waiting for a moment after they were answered. */
  held?: ReadonlySet<string>
  open?: ReadonlySet<string>
  folded?: ReadonlySet<string>
  current?: string | null
  find?: string
} = {}): SessionGroup[] {
  const find = options.find?.trim().toLocaleLowerCase() ?? ''
  const live = sessions.filter((row) => (!row.archived || row.pinned_at) && (!find
    || row.name.toLocaleLowerCase().includes(find) || (row.project ?? '').toLocaleLowerCase().includes(find)))
  const waits = (row: SessionRow) => statusOf(row) === 'waiting' || Boolean(options.held?.has(row.id))
  const groups: SessionGroup[] = []
  // The one that has waited longest first: it is the one to begin with.
  const waiting = live.filter(waits).sort((a, b) => a.last_active_at - b.last_active_at || a.name.localeCompare(b.name))
  if (waiting.length) groups.push({ key: 'waiting', kind: 'waiting', name: '', rows: waiting, hidden: 0, total: waiting.length })

  // In the order they were pinned, so that each keeps its place; with those they sent out, which stand below them. All of them.
  // (One that lasts has a pin of its own, also where another one made it, and goes by that.)
  const byId = new Map(live.map((row) => [row.id, row]))
  const isUnderPinned = (row: SessionRow | undefined, seen = 0): boolean =>
    Boolean(row && seen < 8 && !waits(row) && (row.pinned_at || (!row.lasts && isUnderPinned(byId.get(row.parent_id ?? ''), seen + 1))))
  const pinned = live.filter((row) => !waits(row) && isUnderPinned(row))
    .sort((a, b) => (a.pinned_at ?? Infinity) - (b.pinned_at ?? Infinity) || byRecent(a, b))
  if (pinned.length) {
    const folded = !find && options.folded?.has('pinned')
    groups.push({ key: 'pinned', kind: 'pinned', name: '', rows: folded ? [] : nested(pinned, 'pinned'), hidden: 0, total: pinned.length })
  }

  const rest = live.filter((row) => !waits(row) && !pinned.includes(row)).sort(byRecent)
  const projects = new Map<string, SessionRow[]>()
  const loose: SessionRow[] = []
  for (const row of rest) {
    if (row.project) projects.set(row.project, [...(projects.get(row.project) ?? []), row])
    else loose.push(row)
  }
  const put = (key: string, kind: 'project' | 'loose', name: string, rows: SessionRow[]) => {
    if (!rows.length) return
    const folded = !find && options.folded?.has(key)
    const shown = folded ? [] : find || options.open?.has(key) ? rows : shownOf(rows, options.current ?? null)
    groups.push({ key, kind, name, rows: nested(shown), hidden: folded ? 0 : rows.length - shown.length, total: rows.length })
  }
  for (const [name, rows] of [...projects].sort(([, a], [, b]) => b[0]!.last_active_at - a[0]!.last_active_at)) put(`project:${name}`, 'project', name, rows)
  put('loose', 'loose', '', loose)
  return groups
}

/** How long one that was answered stays where it was, unless its turn ends first: a next question often follows. */
export const HOLD_MS = 8000
