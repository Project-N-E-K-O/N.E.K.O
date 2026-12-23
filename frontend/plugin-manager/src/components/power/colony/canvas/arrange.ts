/**
 * Where the familiars of the colony stand: worked out, not put by hand.
 *
 * The unit is one "body": the size a familiar is drawn at. Each project is one group:
 *
 * 1. Its members take cells of a hexagonal grid (1 apart in a row, 0.8 between rows) that touch
 *    each other, one cell each: a group's area grows with how many are in it, a lone familiar is
 *    one familiar and a little ground.
 * 2. The leader takes the middle cell; the others queue breadth first by who started whom, each
 *    taking the free cell nearest to its starter and to the middle (measured on a wide oval), so
 *    whoever started one stands beside it. Those asleep come last, beside each other. The one
 *    whose question is open is swapped to the edge, its bubble hanging outwards. A cell held
 *    before is kept, so a member coming or going does not move everybody.
 * 3. The groups are relaxed against each other: pulled towards an anchor by how much they matter
 *    (waiting for the user, then busy, idle, all asleep), pushed apart wherever two points of two
 *    groups come closer than their radii. The same data gives the same picture every time.
 * 4. The whole is scaled to fill 85% of the canvas; a familiar is drawn 72 to 160 px (a leader a
 *    tenth larger), and smaller only where a narrow window cannot hold them at 72 (down to FLOOR_PX).
 *
 * That is how it is worked out when first shown, tidied up, or given a canvas of another shape.
 * From then on the groups stay where they are (`carryOn`): how someone stands, who comes and goes
 * only makes those that would crowd each other give way, and the scale and the canvas's height stay
 * while all of it fits. Laid out anew each time, many groups would come to stand elsewhere each time.
 *
 * Once the user moved a group the scale is kept (`Memory.manual`) and the groups only push each
 * other apart from where they are (`settleManual`); nothing is laid out anew until the user tidies.
 * Nothing here touches the page: the canvas draws what this returns.
 */

import { COS, PAD_N, SIN, padShape, padTarget } from './pad'

/** A point. */
export interface Pt { x: number; y: number }

/** How a familiar stands, as far as where it stands goes. */
export type Mood = 'waiting' | 'busy' | 'idle' | 'sleeping'

export interface Body {
  id: string
  leader: boolean
  parent: string | null
  mood: Mood
}

export interface Group {
  key: string
  /** The loose commissions and the messengers: no leader, nobody larger. */
  loose: boolean
  bodies: Body[]
  /** The size of the group's name tag, in pixels (measured). */
  tag: { w: number; h: number }
}

/** What is kept between one layout and the next (and between visits of the page). */
export interface Memory {
  /** The cell each familiar stood in last. */
  slots: Record<string, string>
  /** Where each group stands, in bodies. */
  pos: Record<string, Pt>
  /** The scale the last layout came to, as the guess for the next. */
  sEst: number
  /** Set once the user moved a group: the scale, the middle and the canvas's height stay, nothing is laid out anew. */
  manual: {
    s: number; mx: number; my: number; h?: number
    /** The scale the canvas of this size can hold the groups at, as they stood when it got this size: kept while it does. */
    fit?: { W: number; H: number; shape: string; s: number }
  } | null
  /** The group the user moved last: the others make room for it. */
  hot: string | null
  posKnown: boolean
  /** The canvas the colony was last worked out for (its width, and the height the window gives it), and the scale it came to. */
  base: { W: number; room: number; s: number } | null
  /** How it is drawn since: the scale, the middle, the canvas's height (and what the window gave it then). */
  view: { s: number; mx: number; my: number; H: number; room: number } | null
}

export const newMemory = (): Memory => ({ slots: {}, pos: {}, sEst: 120, manual: null, hot: null, posKnown: false, base: null, view: null })

// ── The measures (in bodies) ────────────────────────────────────
/** Two familiars side by side. */
export const COL = 1.0
/** Two rows: they are wider than high, so rows can stand closer. */
export const ROW = 0.8
/** How far the pad reaches around each familiar (half its width is 0.36). */
export const PAD_R = 0.52
/** Two familiars of two groups stay 2 × this apart: 0.28 of ground between their pads. */
export const MEMBER_R = 0.66
/** What a group's name tag and an open question take (others keep out of it). */
export const GHOST_R = 0.26
/** How much of the canvas the colony fills. */
export const FILL = 0.85
export const MIN_PX = 72
export const MAX_PX = 160
/**
 * Smaller than 72 only where the canvas cannot hold them otherwise (the canvas grows higher first,
 * `ColonyCanvas.vue`), never below this: a dozen projects in a phone-wide window.
 */
export const FLOOR_PX = 40
/** The size the artwork is laid out at: everything else is scaled from it. */
export const BASE_PX = 160
/** Where the middle of a familiar's body is in its square, from the top (152 of 256). */
export const BODY_Y = 0.594
/** A leader is drawn this much larger, in a group of two or more. */
export const LEAD_K = 1.1

// ── Small tools ─────────────────────────────────────────────────
export function hash(text: string): number {
  let x = 2166136261
  for (let i = 0; i < text.length; i += 1) {
    x ^= text.charCodeAt(i)
    x = Math.imul(x, 16777619)
  }
  return x >>> 0
}
/** A random sequence of its own for each name: the same every time. */
export function seeded(text: string): () => number {
  let a = hash(text) || 1
  return () => {
    a = (a + 0x6D2B79F5) | 0
    let t = Math.imul(a ^ (a >>> 15), 1 | a)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}
export const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v))
export const dist = (a: Pt, b: Pt) => Math.hypot(a.x - b.x, a.y - b.y)

// ── Within a group: hexagonal cells from the middle out ─────────
interface Cell extends Pt { key: string }

export function hexCells(n: number): Cell[] {
  const ring = Math.ceil(Math.sqrt(n)) + 2
  const out: Cell[] = []
  for (let r = -ring; r <= ring; r += 1) {
    for (let q = -ring; q <= ring; q += 1) {
      out.push({ x: (q + ((r & 1) ? 0.5 : 0)) * COL, y: r * ROW, key: `${q},${r}` })
    }
  }
  return out
}

/** The order the members take their cells in: the leader, then by who started whom, those asleep last. */
export function memberOrder(list: Body[]): Body[] {
  if (!list.length) return []
  const ids = new Set(list.map(m => m.id))
  const roots = list.filter(m => !m.parent || !ids.has(m.parent))
  const first = roots.find(m => m.leader) ?? roots[0] ?? list[0]!
  const order = [first]
  const queue = [first]
  while (queue.length) {
    const cur = queue.shift()!
    for (const m of list) if (m.parent === cur.id && !order.includes(m)) { order.push(m); queue.push(m) }
  }
  for (const m of list) if (!order.includes(m)) order.push(m)
  const rest = order.slice(1)
  return [order[0]!, ...rest.filter(m => m.mood !== 'sleeping'), ...rest.filter(m => m.mood === 'sleeping')]
}

/** Where each member of a group stands, in bodies from the group's own middle cell. */
export function placeMembers(group: Group, askId: string | null, slots: Record<string, string>): Array<{ id: string; x: number; y: number }> {
  const list = group.bodies
  const order = memberOrder(list)
  const cells = hexCells(list.length)
  const taken = new Map<string, Cell>()
  const at: Record<string, Cell> = {}
  const rnd = seeded(group.key)
  const tilt = rnd() * Math.PI * 2
  const near = (s: Pt) => [...taken.values()].some(o => dist(o, s) < 1.05)
  order.forEach((m, index) => {
    const sticky = slots[m.id]
    const kept = sticky && !taken.has(sticky) ? cells.find(c => c.key === sticky) : undefined
    if (kept && (index === 0 || near(kept))) { taken.set(kept.key, kept); at[m.id] = kept; return }
    if (index === 0) {
      const middle = cells.find(c => c.key === '0,0')!
      taken.set(middle.key, middle); at[m.id] = middle; return
    }
    const anchor = (m.parent && at[m.parent]) || at[order[0]!.id]!
    const sleepers = order.slice(0, index).filter(o => o.mood === 'sleeping').map(o => at[o.id]!)
    const sleepC = sleepers.length
      ? { x: sleepers.reduce((a, s) => a + s.x, 0) / sleepers.length, y: sleepers.reduce((a, s) => a + s.y, 0) / sleepers.length }
      : null
    let best: Cell | null = null
    let bestCost = Infinity
    for (const s of cells) {
      if (taken.has(s.key) || !near(s)) continue
      // From the middle on a wide oval: groups grow sideways, as the canvas does.
      let cost = dist(s, anchor) * (m.mood === 'sleeping' && sleepC ? 0.4 : 1) + Math.hypot(s.x, s.y * 1.4) * 0.6
      if (m.mood === 'sleeping' && sleepC) cost += dist(s, sleepC) * 0.9
      // A tie goes the way the group's seed points: the same every time.
      cost += (((Math.atan2(s.y, s.x) - tilt + Math.PI * 4) % (Math.PI * 2)) * 0.001)
      if (cost < bestCost) { bestCost = cost; best = s }
    }
    taken.set(best!.key, best!); at[m.id] = best!
  })
  // The one whose question is open stands at the edge, the bubble hanging outwards.
  const asker = askId ? list.find(m => m.id === askId) : undefined
  if (asker && list.length > 1) {
    const cx = list.reduce((a, m) => a + at[m.id]!.x, 0) / list.length
    const side = at[asker.id]!.x >= cx ? 1 : -1
    const outer = list.slice().sort((a, b) => side * (at[b.id]!.x - at[a.id]!.x) || Math.abs(at[a.id]!.y) - Math.abs(at[b.id]!.y))[0]!
    if (outer !== asker && side * (at[outer.id]!.x - at[asker.id]!.x) > 0.2) {
      const swap = at[asker.id]!
      at[asker.id] = at[outer.id]!
      at[outer.id] = swap
    }
  }
  for (const m of list) slots[m.id] = at[m.id]!.key
  return list.map(m => ({ id: m.id, x: at[m.id]!.x, y: at[m.id]!.y }))
}

/** How much a group matters: waiting for the user 0, busy 1, idle 2, all asleep 3. */
export function rankOf(list: Body[]): number {
  if (list.some(m => m.mood === 'waiting')) return 0
  if (list.some(m => m.mood === 'busy')) return 1
  if (list.some(m => m.mood === 'idle')) return 2
  return 3
}
// How hard each rank is pulled to its anchor: those waiting for the user the hardest, a little
// forward of the middle; those all asleep the least, so others push them to the side.
const RANK = [
  { k: 0.13, ax: 0, ay: 0.35 },
  { k: 0.1, ax: 0, ay: 0 },
  { k: 0.075, ax: 0, ay: 0 },
  { k: 0.05, ax: 0, ay: -0.2 },
] as const

// ── Between groups ──────────────────────────────────────────────
interface Spot extends Pt { r: number }
export interface Box { x: number; y: number; w: number; h: number }

export interface Cluster {
  key: string
  group: Group
  spots: Array<{ id: string; x: number; y: number }>
  /** The middle of its members. */
  cen: Pt
  /** Its members, its tag and its bubble as points another group keeps out of, and where its pad bridges between its members. */
  pts: Spot[]
  /** The same without the pad's bridges: enough while the groups are still being pulled into place. */
  core: Spot[]
  tagBox: Box
  bubbleBox: (Box & { side: number }) | null
  rank: number
  mass: number
  /** Where it stands (the offset of its own cells), in bodies. */
  o: Pt
  /** How far its points reach from its middle (radii included): two groups further apart than both cannot crowd. */
  reach: number
}

export function buildClusters(groups: Group[], placed: Map<string, Cluster['spots']>, s: number, ask: ArrangeInput['ask']): Cluster[] {
  return groups.map(group => {
    const spots = placed.get(group.key)!
    const cen = { x: spots.reduce((a, sp) => a + sp.x, 0) / spots.length, y: spots.reduce((a, sp) => a + sp.y, 0) / spots.length }
    const pts: Spot[] = spots.map(sp => ({ x: sp.x, y: sp.y, r: MEMBER_R }))
    const bridges: Spot[] = []
    padBridges(group.key, spots, cen, bridges)
    const minX = Math.min(...spots.map(sp => sp.x))
    const maxX = Math.max(...spots.map(sp => sp.x))
    const minY = Math.min(...spots.map(sp => sp.y))
    const tagW = group.tag.w / s
    const tagH = group.tag.h / s
    const tagBox = { x: (minX + maxX) / 2 - tagW / 2, y: minY - 0.78 - tagH / 2, w: tagW, h: tagH }
    // Points along the tag's middle, each wide enough to cover the tag up to its corners and a little
    // more: another group's pad reaches past its familiars' circles where it rounds them off.
    const tagR = Math.max(GHOST_R, Math.hypot(0.18, tagH / 2) + 0.12)
    for (let x = tagBox.x; x <= tagBox.x + tagW + 0.01; x += 0.36) pts.push({ x, y: tagBox.y + tagH / 2, r: tagR })
    let bubbleBox: Cluster['bubbleBox'] = null
    const asker = ask && ask.place !== 'none' ? spots.find(sp => sp.id === ask.id) : undefined
    if (asker && ask) {
      const bw = ask.w / s
      const bh = ask.h / s
      if (ask.place === 'below') {
        // A narrow canvas: under the group, its tail pointing up at the familiar that asks.
        const bottom = Math.max(...spots.map(sp => sp.y)) + PAD_R + 0.3
        bubbleBox = { x: asker.x - bw / 2, y: bottom, w: bw, h: bh, side: 2 }
      } else {
        const side = spots.length === 1 ? 1 : (asker.x >= cen.x ? 1 : -1)
        bubbleBox = { x: side > 0 ? asker.x + 0.52 : asker.x - 0.52 - bw, y: asker.y - bh * 0.62, w: bw, h: bh, side }
      }
      const nx = Math.max(2, Math.ceil(bw / 0.5))
      const ny = Math.max(2, Math.ceil(bh / 0.5))
      for (let i = 0; i <= nx; i += 1) {
        for (let j = 0; j <= ny; j += 1) {
          pts.push({ x: bubbleBox.x + 0.12 + ((bw - 0.24) * i) / nx, y: bubbleBox.y + 0.1 + ((bh - 0.2) * j) / ny, r: GHOST_R })
        }
      }
    }
    const core = pts.slice()
    pts.push(...bridges)
    const reach = pts.reduce((most, p) => Math.max(most, Math.hypot(p.x - cen.x, p.y - cen.y) + p.r), 0)
    return { key: group.key, group, spots, cen, pts, core, tagBox, bubbleBox, rank: rankOf(group.bodies), mass: spots.length + 1, o: { x: 0, y: 0 }, reach }
  })
}

const PAD_OUT = new Float64Array(PAD_N)
/**
 * Where a group's pad reaches out past its familiars' own circles (it is rounded off between them,
 * bridging the hollows): a few points of its edge there, each half the gap kept between two pads,
 * so that another group's pad or tag keeps that gap from the pad itself and not only from the
 * familiars on it.
 */
function padBridges(key: string, spots: Array<{ x: number; y: number }>, cen: Pt, pts: Spot[]) {
  const circles: number[] = []
  for (const sp of spots) circles.push(sp.x - cen.x, sp.y - cen.y, PAD_R)
  padTarget(circles, PAD_R * 0.9, padShape(key), PAD_OUT)
  for (let i = 0; i < PAD_N; i += 4) {
    const x = cen.x + COS[i]! * PAD_OUT[i]!, y = cen.y + SIN[i]! * PAD_OUT[i]!
    const nearest = Math.min(...spots.map(sp => Math.hypot(sp.x - x, sp.y - y)))
    if (nearest > PAD_R + 0.03) pts.push({ x, y, r: MEMBER_R - PAD_R })
  }
}

/** What a group covers, in its own bodies: familiars (with what shows above their heads), pad, tag, and the bubble when asked. */
export function clusterBox(c: Cluster, withBubble: boolean) {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity
  const grow = (ax: number, ay: number, bx: number, by: number) => {
    x0 = Math.min(x0, ax); y0 = Math.min(y0, ay); x1 = Math.max(x1, bx); y1 = Math.max(y1, by)
  }
  for (const sp of c.spots) grow(sp.x - PAD_R - 0.05, sp.y - 0.66, sp.x + PAD_R + 0.05, sp.y + PAD_R + 0.1)
  grow(c.tagBox.x, c.tagBox.y, c.tagBox.x + c.tagBox.w, c.tagBox.y + c.tagBox.h)
  if (withBubble && c.bubbleBox) grow(c.bubbleBox.x, c.bubbleBox.y, c.bubbleBox.x + c.bubbleBox.w, c.bubbleBox.y + c.bubbleBox.h)
  return { x0, y0, x1, y1 }
}

/** The most crowded pair of points of two groups: how far they overlap, and the way from a to b. Null: they do not. */
export function squeeze(a: Cluster, b: Cluster): { worst: number; nx: number; ny: number } | null {
  // Further apart than both reach: no pair of their points can overlap.
  if (a.reach !== undefined && b.reach !== undefined &&
    Math.hypot((b.o.x + b.cen.x) - (a.o.x + a.cen.x), (b.o.y + b.cen.y) - (a.o.y + a.cen.y)) > a.reach + b.reach) return null
  let worst = 0, ex = 0, ey = 0, ed = 0
  for (const p of a.pts) {
    for (const q of b.pts) {
      const dx = (b.o.x + q.x) - (a.o.x + p.x)
      const dy = (b.o.y + q.y) - (a.o.y + p.y)
      // Too far apart to be the most crowded pair so far, told without a square root (this runs millions of times);
      // a hair's breadth is left to the exact comparison, so that rounding changes nothing.
      const within = p.r + q.r - worst
      if (dx * dx + dy * dy > within * within + 1e-9) continue
      const d = Math.hypot(dx, dy)
      const over = p.r + q.r - d
      if (over > worst) { worst = over; ex = dx; ey = dy; ed = d }
    }
  }
  if (worst <= 0) return null
  if (ed < 1e-4) {
    ex = (b.o.x + b.cen.x) - (a.o.x + a.cen.x)
    ey = (b.o.y + b.cen.y) - (a.o.y + a.cen.y)
    ed = Math.hypot(ex, ey)
    if (ed < 1e-4) { ex = 1; ey = 0.3; ed = Math.hypot(ex, ey) }
  }
  return { worst, nx: ex / ed, ny: ey / ed }
}

/** Side bounds that keep groups from jamming wider than the canvas while relaxing. */
interface SideWall { half: number; span: Map<Cluster, readonly [number, number]> }

function makeSideWall(clusters: Cluster[], half: number): SideWall {
  return {
    half,
    span: new Map(clusters.map(c => { const b = clusterBox(c, true); return [c, [b.x0, b.x1]] as const })),
  }
}

/** Clamp a group horizontally inside `[-wall.half, wall.half]`, returning how far it was held back. */
function clampX(c: Cluster, wall: SideWall): number {
  const [x0, x1] = wall.span.get(c)!
  const lo = -wall.half - x0
  const hi = wall.half - x1
  const next = lo > hi ? (lo + hi) / 2 : clamp(c.o.x, lo, hi)
  const blocked = Math.abs(next - c.o.x)
  c.o.x = next
  return blocked
}

/**
 * Lay the groups out against each other: each pulled to the anchor of its rank (harder up and
 * down than sideways, so the colony comes out as wide as the canvas), then the most crowded pair
 * of each two pushed apart; at the end only pushed, until none crowds another. Where `maxHalfX` is
 * given, horizontal pushes that would carry groups past the canvas's sides turn into vertical
 * slides so narrow canvases stack instead of jamming side by side.
 */
export function relax(clusters: Cluster[], aspect: number, memory: Memory, maxHalfX?: number) {
  const ITER = 420
  const stretch = Math.min(aspect * aspect, 4)
  const wall = maxHalfX !== undefined ? makeSideWall(clusters, maxHalfX) : undefined
  // Where they start: by rank (those waiting first, then by key) along a sunflower spiral squashed
  // to the canvas; the i-th √i from the middle. One laid out before starts where it was.
  const order = clusters.slice().sort((a, b) => a.rank - b.rank || hash(a.key) - hash(b.key))
  const mean = clusters.reduce((a, c) => a + Math.sqrt(c.spots.length), 0) / Math.max(clusters.length, 1)
  order.forEach((c, i) => {
    const was = memory.pos[c.key]
    if (was) { c.o = { x: was.x, y: was.y }; return }
    const rnd = seeded(`${c.key}:start`)
    const ang = i * 2.39996 + rnd() * 0.5
    const far = (1.1 + mean) * Math.sqrt(i + 0.3) * (memory.posKnown ? 1.6 : 1)
    c.o = { x: Math.cos(ang) * far * Math.sqrt(aspect) - c.cen.x, y: Math.sin(ang) * far / Math.sqrt(aspect) - c.cen.y }
    if (wall) clampX(c, wall)
  })
  // Pulled into place by the familiars, tags and bubble alone; the pads' bridges count in the pushing at the end.
  const full = clusters.map(c => c.pts)
  for (const c of clusters) c.pts = c.core
  for (let it = 0; it < ITER; it += 1) {
    const t = it / ITER
    const cool = t < 0.75 ? 1 : (1 - t) * 4
    for (const c of clusters) {
      const g = RANK[c.rank]!
      c.o.x += (g.ax - (c.o.x + c.cen.x)) * g.k * cool
      c.o.y += (g.ay - (c.o.y + c.cen.y)) * g.k * cool * stretch
      if (wall) clampX(c, wall)
    }
    for (let i = 0; i < clusters.length; i += 1) for (let j = i + 1; j < clusters.length; j += 1) push(clusters[i]!, clusters[j]!, wall)
  }
  clusters.forEach((c, i) => { c.pts = full[i]! })
  pushApart(clusters, 0, wall)
}

const NONE: ReadonlySet<string> = new Set()
/**
 * Push the most crowded pair of points of two groups apart, the lighter group further. How much they crowded each
 * other. One in the user's hand (`pinned`) stays; two of them wait to be parted until one is let go.
 */
function push(a: Cluster, b: Cluster, wall?: SideWall, pinned = NONE) {
  const holdA = pinned.has(a.key), holdB = pinned.has(b.key)
  const hit = holdA && holdB ? null : squeeze(a, b)
  if (!hit) return 0
  const wa = holdA ? 0 : holdB ? 1 : b.mass / (a.mass + b.mass)
  const wb = 1 - wa
  a.o.x -= hit.nx * hit.worst * wa; a.o.y -= hit.ny * hit.worst * wa
  b.o.x += hit.nx * hit.worst * wb; b.o.y += hit.ny * hit.worst * wb
  if (wall) {
    const ba = clampX(a, wall)
    const bb = clampX(b, wall)
    if (ba + bb > 1e-4) {
      const sy = (b.o.y + b.cen.y) - (a.o.y + a.cen.y)
      const dir = Math.abs(sy) > 1e-3 ? (sy > 0 ? 1 : -1) : (a.rank !== b.rank ? (b.rank > a.rank ? 1 : -1) : (hash(b.key) >= hash(a.key) ? 1 : -1))
      a.o.y -= ba * dir
      b.o.y += bb * dir
    }
  }
  return hit.worst
}
/** Push the groups apart until none crowds another (by more than `slack`). */
function pushApart(clusters: Cluster[], slack = 0, wall?: SideWall, pinned = NONE) {
  for (let it = 0; it < 800; it += 1) {
    let most = 0
    for (let i = 0; i < clusters.length; i += 1) for (let j = i + 1; j < clusters.length; j += 1) most = Math.max(most, push(clusters[i]!, clusters[j]!, wall, pinned))
    if (most <= slack) break
  }
}

/**
 * Each group goes on from where it stands; a new one takes the first place from the middle out where
 * it crowds nobody, no further to the side than `half` (what the canvas is wide enough for; there is
 * always more below); those that crowd each other all the same (one grew) give way, but not one in
 * the user's hand (`pinned`).
 */
function makeRoom(clusters: Cluster[], aspect: number, mid: Pt, half: number, memory: Memory, pinned: ReadonlySet<string>) {
  const placed: Cluster[] = []
  for (const c of clusters) {
    const was = memory.pos[c.key]
    if (was) { c.o = { x: was.x, y: was.y }; placed.push(c) }
  }
  const wide = Math.sqrt(aspect)
  for (const c of clusters) {
    if (memory.pos[c.key]) continue
    const b = clusterBox(c, true)
    let free: Pt | null = null
    for (let k = 0; k < 1200; k += 1) {
      const r = 0.45 * Math.sqrt(k), a = k * 2.39996
      c.o = { x: mid.x + Math.cos(a) * r * wide - c.cen.x, y: mid.y + (Math.sin(a) * r) / wide - c.cen.y }
      if (placed.some(o => squeeze(c, o))) continue
      free ??= c.o
      if (c.o.x + b.x0 >= mid.x - half && c.o.x + b.x1 <= mid.x + half) { free = c.o; break }
    }
    if (free) c.o = free
    placed.push(c)
  }
  // Less than that is rounding, not crowding.
  pushApart(clusters, 5e-4, undefined, pinned)
}

/**
 * After the user moved a group: each group goes on from where it stood (a new one takes the first
 * free place near the middle), and they only push each other apart, kept inside the canvas. The
 * group moved last does not give way; the others do (sliding along an edge they are pushed into).
 * One caught between an edge and another group then walks to the nearest free place; only where
 * the canvas is too full for that do all give way, the one moved last a little as well (one in
 * the user's hand does not even then).
 */
/** Bring a group back inside the canvas (all of it: familiars, pad, tag), where it reaches out. */
export function keepInside(c: Cluster, W: number, H: number, s: number, mx: number, my: number) {
  const hw = W / 2 / s
  const hh = H / 2 / s
  const b = clusterBox(c, false)
  const lo = { x: mx - hw + 0.04 - b.x0, y: my - hh + 0.04 - b.y0 }
  const hi = { x: mx + hw - 0.04 - b.x1, y: my + hh - 0.04 - b.y1 }
  c.o.x = lo.x > hi.x ? (lo.x + hi.x) / 2 : clamp(c.o.x, lo.x, hi.x)
  c.o.y = lo.y > hi.y ? (lo.y + hi.y) / 2 : clamp(c.o.y, lo.y, hi.y)
}

export function settleManual(
  clusters: Cluster[], W: number, H: number, s: number, mx: number, my: number, memory: Memory, pinned = NONE,
) {
  // What stays where it is while the others make room: the group moved last, and any in the user's hand (that one
  // whatever else there is: where it is let go counts from where it was picked up).
  const stays = (c: Cluster) => c.key === memory.hot || pinned.has(c.key)
  const fitIn = (c: Cluster) => keepInside(c, W, H, s, mx, my)
  const placed: Cluster[] = []
  const fresh: Cluster[] = []
  for (const c of clusters) {
    const was = memory.pos[c.key]
    if (was) { c.o = { x: was.x, y: was.y }; placed.push(c) } else fresh.push(c)
  }
  for (const c of fresh) {
    // A new group: along a spiral out from the middle, the first place nobody crowds.
    for (let k = 0; k < 240; k += 1) {
      const r = 0.45 * Math.sqrt(k)
      const a = k * 2.39996
      c.o = { x: mx + Math.cos(a) * r * Math.sqrt(W / H) - c.cen.x, y: my + Math.sin(a) * r / Math.sqrt(W / H) - c.cen.y }
      fitIn(c)
      if (!placed.some(o => squeeze(c, o))) break
    }
    placed.push(c)
  }
  // Push one group: what an edge holds back of the push turns into a slide along that edge.
  const shove = (c: Cluster, dx: number, dy: number, from: Cluster) => {
    if (Math.abs(dx) + Math.abs(dy) < 1e-6) return
    const x0 = c.o.x + dx
    const y0 = c.o.y + dy
    c.o.x = x0; c.o.y = y0
    fitIn(c)
    const bx = Math.min(Math.abs(x0 - c.o.x), Math.abs(dx))
    const by = Math.min(Math.abs(y0 - c.o.y), Math.abs(dy))
    if (bx + by < 1e-4) return
    const sx = (c.o.x + c.cen.x) - (from.o.x + from.cen.x)
    const sy = (c.o.y + c.cen.y) - (from.o.y + from.cen.y)
    c.o.x += by * (sx >= 0 ? 1 : -1)
    c.o.y += bx * (sy >= 0 ? 1 : -1)
    fitIn(c)
  }
  const crowded = (c: Cluster) => clusters.some(o => {
    if (o === c) return false
    const hit = squeeze(c, o)
    return !!hit && hit.worst >= 1e-3
  })
  const pushAll = (heavy: (c: Cluster) => number, rounds: number) => {
    let moved = true
    for (let it = 0; it < rounds && moved; it += 1) {
      moved = false
      for (let i = 0; i < clusters.length; i += 1) {
        for (let j = i + 1; j < clusters.length; j += 1) {
          const a = clusters[i]!, b = clusters[j]!
          const holdA = pinned.has(a.key), holdB = pinned.has(b.key)
          if (holdA && holdB) continue
          const hit = squeeze(a, b)
          // A thousandth of a body is rounding, not crowding (or it would push for ever).
          if (!hit || hit.worst < 1e-3) continue
          const wa = holdA ? 0 : holdB ? 1 : heavy(b) / (heavy(a) + heavy(b))
          const wb = 1 - wa
          shove(a, -hit.nx * hit.worst * wa, -hit.ny * hit.worst * wa, b)
          shove(b, hit.nx * hit.worst * wb, hit.ny * hit.worst * wb, a)
          moved = true
        }
      }
    }
    return moved
  }
  for (const c of clusters) fitIn(c)
  const hotHeavy = (c: Cluster) => (stays(c) ? 1e6 : c.mass)
  if (!pushAll(hotHeavy, 240)) return
  for (const c of clusters) {
    if (stays(c) || !crowded(c)) continue
    const from = { x: c.o.x, y: c.o.y }
    let found = false
    for (let k = 1; k < 400 && !found; k += 1) {
      const r = 0.36 * Math.sqrt(k)
      const a = k * 2.39996
      c.o = { x: from.x + Math.cos(a) * r, y: from.y + Math.sin(a) * r }
      fitIn(c)
      found = !crowded(c)
    }
    if (!found) c.o = from
  }
  if (!pushAll(hotHeavy, 120)) return
  pushAll(c => c.mass, 400)
}

// ── The whole layout ────────────────────────────────────────────
export interface CatSpot {
  id: string
  group: string
  /** The middle of its body, in pixels of the canvas. */
  x: number
  y: number
  /** How large it is drawn, in pixels. */
  size: number
  lead: boolean
}
export interface GroupSpot {
  key: string
  rank: number
  cats: CatSpot[]
  /** Where the middle of its tag is, in pixels. */
  tagAt: Pt
  /** Where the bubble was given room (its top left corner, in pixels), and where of the familiar: 1 right, -1 left, 2 below, -2 above. */
  bubble: { x: number; y: number; side: number } | null
}
export interface Layout {
  /** Pixels per body. */
  s: number
  /** The point of the world at the middle of the canvas, in bodies. */
  mx: number
  my: number
  W: number
  H: number
  cats: CatSpot[]
  groups: GroupSpot[]
  clusters: Cluster[]
  askId: string | null
}
export interface ArrangeInput {
  groups: Group[]
  W: number
  H: number
  /**
   * The open question: whose it is and how large its bubble is, in pixels, and where room is kept
   * for it: beside its familiar (`side`, the default), under its group (`below`: a narrow canvas,
   * where beside it would take most of the width), or nowhere (`none`; `placeBubble` then finds it
   * the place that covers least).
   */
  ask: { id: string; w: number; h: number; place?: 'side' | 'below' | 'none' } | null
  /** Draw the canvas only as high as the colony needs (but not below this): a canvas grown for a narrow window. */
  shrinkTo?: number
  /** Groups in the user's hand (being dragged): others make room for them, they do not move. */
  pinned?: ReadonlySet<string>
}

export const sizeOf = (s: number, lead: boolean) => Math.min(MAX_PX, s * (lead ? LEAD_K : 1))
export const isLead = (group: Group, body: Body) => body.leader && !group.loose && group.bodies.length > 1

/** One whole layout: members in their cells, groups relaxed (or settled after a move), scaled to the canvas. */
export function arrange(input: ArrangeInput, memory: Memory): Layout {
  const { W, ask } = input
  let H = input.H
  const groups = input.groups.filter(g => g.bodies.length)
  const placed = new Map(groups.map(g => [g.key, placeMembers(g, ask?.id ?? null, memory.slots)] as const))
  // As wide as the canvas: a narrow window's canvas is higher than wide, and so is the colony then.
  const aspect = aspectOf(W, H)
  let s = memory.sEst
  let mx = 0
  let my = 0
  let clusters: Cluster[]
  if (memory.manual) {
    s = memory.manual.s; mx = memory.manual.mx; my = memory.manual.my
    clusters = buildClusters(groups, placed, s, ask)
    // The canvas got smaller than the groups as they stand: drawn smaller (where they stand, kept), never below the
    // floor. Worked out when the canvas gets another size only: moving a group does not draw the others another size
    // (nor make them stand elsewhere on the canvas); one taken past an edge is kept inside instead.
    const m = memory.manual
    // Worked out anew where the canvas or what is in the groups (who, how many) changed: a group grown wider may not fit.
    // And the bubble: room kept for it (or no longer) changes what the canvas has to hold.
    const shape = `${clusters.map(c => `${c.key}:${c.spots.length}`).join(',')}|${ask ? `${ask.id}:${ask.w}:${ask.h}:${ask.place ?? 'side'}` : ''}`
    if (!m.fit || m.fit.W !== W || m.fit.H !== H || m.fit.shape !== shape) m.fit = { W, H, shape, s: fitsIn(clusters, memory, W, H) }
    const fit = m.fit.s
    if (fit < s) {
      s = Math.max(FLOOR_PX, fit)
      clusters = buildClusters(groups, placed, s, ask)
    }
    settleManual(clusters, W, H, s, mx, my, memory, input.pinned)
  } else {
    let box = { x0: 0, y0: 0, x1: 0, y1: 0 }
    clusters = []
    for (let pass = 0; pass < 3; pass += 1) {
      clusters = buildClusters(groups, placed, s, ask)
      const wallHalf = W < H ? (0.48 * W) / Math.min(s, MIN_PX) : (0.48 * W) / FLOOR_PX
      relax(clusters, aspect, memory, wallHalf)
      box = colonyBox(clusters)
      const next = scaleFor(box, W, H)
      const settled = Math.abs(next - s) / s < 0.06
      s = next
      if (settled) break
    }
    memory.sEst = s
    mx = (box.x0 + box.x1) / 2
    my = (box.y0 + box.y1) / 2
    if (input.shrinkTo !== undefined) H = trimmed(H, input.shrinkTo, box, s)
  }
  standHere(clusters, memory)
  return draw(clusters, s, mx, my, W, H, ask?.id ?? null)
}
function standHere(clusters: Cluster[], memory: Memory) {
  for (const c of clusters) memory.pos[c.key] = { x: c.o.x, y: c.o.y }
  memory.posKnown = clusters.length > 0
}

interface Edges { x0: number; y0: number; x1: number; y1: number }
const aspectOf = (W: number, H: number) => clamp(W / Math.max(H, 1), 0.2, 2.6)
/** What all the groups cover together, in bodies. */
function colonyBox(clusters: Cluster[]): Edges {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity
  for (const c of clusters) {
    const b = clusterBox(c, true)
    x0 = Math.min(x0, c.o.x + b.x0); y0 = Math.min(y0, c.o.y + b.y0)
    x1 = Math.max(x1, c.o.x + b.x1); y1 = Math.max(y1, c.o.y + b.y1)
  }
  return clusters.length ? { x0, y0, x1, y1 } : { x0: -1, y0: -1, x1: 1, y1: 1 }
}
/** The scale that fills the canvas with that: 72 to 160 pixels, smaller only where the canvas cannot hold it at 72. */
function scaleFor(box: Edges, W: number, H: number) {
  const bw = Math.max(box.x1 - box.x0, 1)
  const bh = Math.max(box.y1 - box.y0, 1)
  const fit = Math.min((0.96 * W) / bw, (0.96 * H) / bh)
  return Math.min(clamp(Math.min((FILL * W) / bw, (FILL * H) / bh), MIN_PX, MAX_PX), Math.max(fit, FLOOR_PX))
}
/** A canvas grown to `H` only as high as the colony needs, but not below `room`. */
const trimmed = (H: number, room: number, box: Edges, s: number) => Math.max(room, Math.min(H, Math.ceil(((box.y1 - box.y0) * s) / FILL)))
/** The next height to try where the familiars come out smaller than MIN_PX (a narrow window), up to four times the window's. */
const higher = (H: number, room: number, s: number) => Math.min(Math.round(H * Math.max(1.25, (MIN_PX / s) ** 2)), room * 4)

/** A canvas of another shape by more than this (a sixth) is laid out anew. */
const RESHAPED = 0.15
/**
 * The worked-out layout in a canvas `W` wide, where the window gives it `room` of height. Where the familiars
 * would be drawn smaller than MIN_PX (a narrow window), the canvas grows, up to four times as high, the colony is
 * laid out higher, and the canvas is then drawn only as high as the colony needs (it starts at the top, not in the
 * middle of an empty field); the page scrolls. Laid out once, it is carried on from there (`carryOn`), also while
 * a group is in the user's hand (`pinned`): where it is let go counts from where it was picked up.
 */
export function workOut({ groups, W, room, ask, pinned = NONE }: Pick<ArrangeInput, 'groups' | 'W' | 'ask' | 'pinned'> & { room: number }, memory: Memory): Layout {
  const { base, view } = memory
  let L: Layout | null = null
  const known = groups.filter(g => memory.pos[g.key]).length
  const alike = !!base && known * 2 >= groups.length && Math.abs(Math.log((W / room) / (base.W / base.room))) < RESHAPED
  if (base && view && (alike || pinned.size)) {
    L = carryOn(groups, W, room, ask, view, memory, pinned)
    // Too wide by now to be drawn at a readable size that way, where it was before (or much smaller than it was): laid out anew.
    const least = MIN_PX - 0.5
    if (!pinned.size && L.s < least && (base.s >= least || L.s < base.s * 0.9)) L = null
  }
  if (!L) {
    // From the beginning, as if first shown: pressed together again from where they were, many would come out anyhow.
    const { sEst } = newMemory()
    Object.assign(memory, { pos: {}, posKnown: false, sEst })
    let H = room
    L = arrange({ groups, W, H, ask }, memory)
    for (let pass = 0; pass < 4 && L.s < MIN_PX - 0.5 && H < room * 4; pass += 1) {
      H = higher(H, room, L.s)
      // Lay out afresh for the taller aspect instead of reusing positions or stale sEst from the shorter canvas.
      Object.assign(memory, { pos: {}, posKnown: false, sEst })
      L = arrange({ groups, W, H, ask, shrinkTo: room }, memory)
    }
    // As it would stand next time: what that still moves a little is moved now, before it is shown.
    L = carryOn(groups, W, room, ask, { s: L.s, mx: L.mx, my: L.my, H: L.H, room }, memory, pinned)
    memory.base = { W, room, s: L.s }
  }
  memory.view = { s: L.s, mx: L.mx, my: L.my, H: L.H, room }
  return L
}

/** The layout carried on from the last one: the groups stay, only making room; drawn as before while all of it fits, or one is in hand. */
function carryOn(
  all: Group[], W: number, room: number, ask: ArrangeInput['ask'], view: NonNullable<Memory['view']>, memory: Memory, pinned: ReadonlySet<string>,
): Layout {
  const groups = all.filter(g => g.bodies.length)
  const placed = new Map(groups.map(g => [g.key, placeMembers(g, ask?.id ?? null, memory.slots)] as const))
  let { s, mx, my } = view
  let H = view.H > view.room ? Math.max(view.H, room) : room
  let clusters = buildClusters(groups, placed, s, ask)
  const settle = () => { makeRoom(clusters, aspectOf(W, H), { x: view.mx, y: view.my }, (0.48 * W) / MIN_PX, memory, pinned); standHere(clusters, memory) }
  settle()
  let box = colonyBox(clusters)
  const hw = (0.48 * W) / s, hh = (0.48 * H) / s
  const fits = box.x0 >= mx - hw && box.x1 <= mx + hw && box.y0 >= my - hh && box.y1 <= my + hh
  // Not lost in it either: far fewer than there were (they could be drawn a good deal larger, or the canvas much lower).
  const full = scaleFor(box, W, H) < s * 1.3 && (H <= room || (box.y1 - box.y0) * s > H * FILL * 0.7)
  if ((!fits || !full) && !pinned.size) {
    for (let pass = 0; pass < 3; pass += 1) {
      H = room
      let next = scaleFor(box, W, H)
      for (let grow = 0; grow < 4 && next < MIN_PX - 0.5 && H < room * 4; grow += 1) { H = higher(H, room, next); next = scaleFor(box, W, H) }
      const settled = Math.abs(next - s) / s < 0.06
      s = next
      // At another scale the tags and the bubble are of another size to the familiars.
      clusters = buildClusters(groups, placed, s, ask)
      settle()
      box = colonyBox(clusters)
      if (settled) break
    }
    mx = (box.x0 + box.x1) / 2
    my = (box.y0 + box.y1) / 2
    if (H > room) H = trimmed(H, room, box, s)
  }
  memory.sEst = s
  return draw(clusters, s, mx, my, W, H, ask?.id ?? null)
}

/** The largest scale at which the groups, where they stand now (`memory.pos`), fit in the canvas. */
function fitsIn(clusters: Cluster[], memory: Memory, W: number, H: number) {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity
  for (const c of clusters) {
    const o = memory.pos[c.key]
    if (!o) continue
    const b = clusterBox(c, true)
    x0 = Math.min(x0, o.x + b.x0); y0 = Math.min(y0, o.y + b.y0); x1 = Math.max(x1, o.x + b.x1); y1 = Math.max(y1, o.y + b.y1)
  }
  if (x0 === Infinity) return Infinity
  return Math.min((0.96 * W) / Math.max(x1 - x0, 1), (0.96 * H) / Math.max(y1 - y0, 1))
}

/** World (bodies) to the canvas (pixels). */
export const toPx = (L: Pick<Layout, 's' | 'mx' | 'my' | 'W' | 'H'>, p: Pt): Pt => ({ x: L.W / 2 + (p.x - L.mx) * L.s, y: L.H / 2 + (p.y - L.my) * L.s })
/** The canvas (pixels) to the world (bodies). */
export const toWorld = (L: Pick<Layout, 's' | 'mx' | 'my' | 'W' | 'H'>, p: Pt): Pt => ({ x: (p.x - L.W / 2) / L.s + L.mx, y: (p.y - L.H / 2) / L.s + L.my })

function draw(clusters: Cluster[], s: number, mx: number, my: number, W: number, H: number, askId: string | null): Layout {
  const L = { s, mx, my, W, H }
  const cats: CatSpot[] = []
  const groups: GroupSpot[] = clusters.map(c => {
    const bodies = new Map(c.group.bodies.map(b => [b.id, b]))
    const mine = c.spots.map(sp => {
      const lead = isLead(c.group, bodies.get(sp.id)!)
      const at = toPx(L, { x: c.o.x + sp.x, y: c.o.y + sp.y })
      const cat = { id: sp.id, group: c.key, x: at.x, y: at.y, size: sizeOf(s, lead), lead }
      cats.push(cat)
      return cat
    })
    return {
      key: c.key, rank: c.rank, cats: mine,
      tagAt: toPx(L, { x: c.o.x + c.tagBox.x + c.tagBox.w / 2, y: c.o.y + c.tagBox.y + c.tagBox.h / 2 }),
      bubble: c.bubbleBox ? { ...toPx(L, { x: c.o.x + c.bubbleBox.x, y: c.o.y + c.bubbleBox.y }), side: c.bubbleBox.side } : null,
    }
  })
  return { ...L, cats, groups, clusters, askId }
}

/**
 * Where the open question's bubble goes: where the layout gave it room, unless that covers a
 * familiar or a tag or leaves the canvas; then the nearest free place around its familiar: either
 * side, or under or above its group. It never covers the familiar that asks if any place does not;
 * covering others of its group is worse than covering another group. `side`: 1 right of the
 * familiar, -1 left, 2 below its group, -2 above it.
 */
export function placeBubble(L: Layout, size: { w: number; h: number }, tags: Map<string, { w: number; h: number }>): { x: number; y: number; side: number } | null {
  const cat = L.cats.find(c => c.id === L.askId)
  if (!cat) return null
  const reserved = L.groups.find(g => g.key === cat.group)?.bubble ?? null
  const { w: bw, h: bh } = size
  const catBox = (c: CatSpot) => ({ x: c.x - c.size * 0.4, y: c.y - c.size * 0.62, w: c.size * 0.8, h: c.size * 0.98 })
  // How bad covering each is: the one that asks never, its group's others more than anyone else.
  const boxes = L.cats.map(c => ({ ...catBox(c), weight: c.id === cat.id ? 5000 : c.group === cat.group ? 150 : 50 }))
  for (const g of L.groups) {
    const t = tags.get(g.key)
    if (t) boxes.push({ x: g.tagAt.x - t.w / 2 - 6, y: g.tagAt.y - t.h / 2 - 6, w: t.w + 12, h: t.h + 12, weight: 50 })
  }
  const overlap = (b: Pt) => boxes.reduce((sum, o) => {
    const ix = Math.max(0, Math.min(b.x + bw, o.x + o.w) - Math.max(b.x, o.x))
    const iy = Math.max(0, Math.min(b.y + bh, o.y + o.h) - Math.max(b.y, o.y))
    return sum + ix * iy * o.weight
  }, 0)
  const inside = (b: { x: number; y: number; side: number }) => ({
    x: clamp(b.x, 8, Math.max(8, L.W - bw - 8)), y: clamp(b.y, 8, Math.max(8, L.H - bh - 8)), side: b.side,
  })
  const cands: Array<{ x: number; y: number; side: number }> = []
  if (reserved) cands.push(inside(reserved))
  const gap = cat.size * 0.5
  for (const side of [1, -1]) {
    for (const fy of [-0.62, -0.95, -0.3, -1.3, 0]) cands.push(inside({ x: side > 0 ? cat.x + gap : cat.x - gap - bw, y: cat.y + bh * fy, side }))
  }
  // Under and above its group (tag included), across from the familiar.
  const own = L.cats.filter(c => c.group === cat.group)
  const tagged = L.groups.find(g => g.key === cat.group)
  const top = Math.min(...own.map(c => c.y - c.size * 0.66), tagged ? tagged.tagAt.y - 18 : Infinity)
  const bottom = Math.max(...own.map(c => c.y + c.size * 0.5))
  for (const fx of [-0.5, -0.2, -0.8]) {
    cands.push(inside({ x: cat.x + bw * fx, y: bottom + 10, side: 2 }))
    cands.push(inside({ x: cat.x + bw * fx, y: top - bh - 10, side: -2 }))
  }
  let best = cands[0]!
  let bestCost = Infinity
  const pick = (b: { x: number; y: number; side: number }, off = 0) => {
    const cost = overlap(b) + Math.hypot(b.x + bw / 2 - cat.x, b.y + bh / 2 - cat.y) + off
    if (cost < bestCost) { bestCost = cost; best = b }
  }
  cands.forEach((b, i) => pick(b, i === 0 && reserved ? -40 : 0))
  // Every one of those covers something: a tag wider than its familiars (long words) reaches under all of them.
  // Then beside the tag's end, a little farther from the familiar.
  const tag = tags.get(cat.group)
  if (tagged && tag && overlap(best) > 0) {
    for (const fy of [-0.62, -0.95, -0.3, -1.3, 0]) {
      const y = cat.y + bh * fy
      pick(inside({ x: Math.max(cat.x + gap, tagged.tagAt.x + tag.w / 2 + 8), y, side: 1 }))
      pick(inside({ x: Math.min(cat.x - gap, tagged.tagAt.x - tag.w / 2 - 8) - bw, y, side: -1 }))
    }
  }
  return best
}
