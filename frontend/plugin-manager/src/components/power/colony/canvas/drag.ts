/**
 * What a drag comes to: where a group gathers once familiars of it were dragged away and let go,
 * and whether a group let go near another moves up against it.
 *
 * How fast each one walks there is its mass (`FEEL.BODY`, the engine's business); where the group
 * gathers is weighed by "say" (`FEEL.SAY`), apart from mass: drag a leader and the group follows
 * it; drag one light one and it walks back alone; drag two or more within a moment and the group
 * gathers where they were taken.
 */
import { FEEL, type BodyKind } from './feel'
import { squeeze, toWorld, type Cluster, type Layout, type Pt } from './arrange'

export interface Sayer {
  id: string
  kind: BodyKind
  /** Dragged away and let go, waiting there for its group to gather. */
  held: boolean
}

/** The say of each familiar of one group in where it gathers. */
export function sayWeights(list: Sayer[]): Map<string, number> {
  const Y = FEEL.SAY
  const strays = list.filter(r => r.held && r.kind !== 'lead').length
  const heldW = strays <= 1 ? Y.heldOne : Math.min(Y.heldCap, Y.heldMany + Y.heldStep * (strays - 2))
  const w = new Map<string, number>()
  for (const r of list) w.set(r.id, r.kind === 'lead' ? Y.lead : (r.held ? heldW : Y.member))
  const lead = list.find(r => r.kind === 'lead' && r.held)
  if (lead) {
    let rest = 0
    w.forEach((v, id) => { if (id !== lead.id) rest += v })
    w.set(lead.id, Math.max(Y.lead, Y.leadHeld * rest))
  }
  return w
}

/**
 * Where a group stands once it gathered: the point its familiars are at now (pixels), weighed by
 * say, is where its cells, weighed the same, come to lie. Returns the group's new place (bodies)
 * and that point (pixels).
 */
export function gatherAt(L: Layout, cells: Array<{ id: string; x: number; y: number }>, now: Map<string, Pt>, say: Map<string, number>): { o: Pt; at: Pt } | null {
  let M = 0, x = 0, y = 0
  now.forEach((p, id) => {
    const m = say.get(id) ?? FEEL.SAY.member
    M += m; x += m * p.x; y += m * p.y
  })
  if (!M) return null
  const at = { x: x / M, y: y / M }
  let lm = 0, lx = 0, ly = 0
  for (const sp of cells) {
    // The same familiars on both sides: one that only just came (not standing anywhere yet) counts on neither.
    if (!now.has(sp.id)) continue
    const m = say.get(sp.id) ?? FEEL.SAY.member
    lm += m; lx += m * sp.x; ly += m * sp.y
  }
  if (!lm) return null
  const w = toWorld(L, at)
  return { o: { x: w.x - lx / lm, y: w.y - ly / lm }, at }
}

/** The narrowest gap between two groups (bodies; below 0 where they overlap), and the way across it from a to b. */
export function gapBetween(a: Cluster, b: Cluster): { gap: number; nx: number; ny: number } {
  let gap = Infinity, nx = 1, ny = 0
  for (const p of a.pts) {
    for (const q of b.pts) {
      const dx = (b.o.x + q.x) - (a.o.x + p.x)
      const dy = (b.o.y + q.y) - (a.o.y + p.y)
      const d = Math.hypot(dx, dy)
      const g = d - p.r - q.r
      if (g < gap) { gap = g; nx = d > 1e-6 ? dx / d : 1; ny = d > 1e-6 ? dy / d : 0 }
    }
  }
  return { gap, nx, ny }
}

/** Within this of each other (bodies), two groups stand against each other already. */
const TOUCH = 0.02

/**
 * Whether a group let go near another moves up against it: the nearest other group with a gap of
 * more than nothing and at most `range` bodies (one it stands against already does not count).
 * Returns how far the group moves (bodies) and which group it now stands against; null where none
 * is that near, or where it overlaps one (the others then make room, which leaves them against it).
 */
export function snapShift(hot: Cluster, others: Cluster[], range = FEEL.SNAP): { dx: number; dy: number; to: string } | null {
  let target: Cluster | null = null
  let best = Infinity
  for (const o of others) {
    if (o === hot) continue
    const { gap } = gapBetween(hot, o)
    if (gap < -TOUCH) return null
    if (gap <= TOUCH) continue
    if (gap < best) { best = gap; target = o }
  }
  if (!target || best > range) return null
  const from = { x: hot.o.x, y: hot.o.y }
  // Across the narrowest gap; where moving that way brings another pair of the two too close,
  // back along that pair, until the nearest pair just touches.
  for (let it = 0; it < 24; it += 1) {
    const { gap, nx, ny } = gapBetween(hot, target)
    if (Math.abs(gap) < 1e-3) break
    hot.o.x += nx * gap
    hot.o.y += ny * gap
  }
  const shift = { dx: hot.o.x - from.x, dy: hot.o.y - from.y, to: target.key }
  hot.o = from
  return shift
}

/** Whether two groups overlap now. */
export const crowd = (a: Cluster, b: Cluster) => !!squeeze(a, b)
