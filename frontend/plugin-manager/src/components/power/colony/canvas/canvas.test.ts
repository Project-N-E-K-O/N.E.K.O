import { describe, expect, it } from 'vitest'
import {
  BASE_PX, BODY_Y, FLOOR_PX, LEAD_K, MAX_PX, MEMBER_R, MIN_PX, PAD_R, arrange, buildClusters, dist, hexCells, memberOrder, newMemory, placeBubble, placeMembers, settleManual, squeeze,
  toPx, toWorld, workOut,
} from './arrange'
import type { Body, Group, Memory, Mood } from './arrange'
import { FEEL } from './feel'
import { gapBetween, gatherAt, sayWeights, snapShift } from './drag'
import { narrate } from './narrate'
import { COS, PAD_N, SIN, integrate, padShape, padTarget, ringPath } from './pad'
import { padCircles, padRest } from './paint'
import { PLACE_KEY_MAX, PLACE_PREFIX, fromPercent, isPlaceKey, placeKey, placesOf, toPercent } from './persist'

const body = (id: string, over: Partial<Body> = {}): Body => ({ id, leader: false, parent: null, mood: 'idle', ...over })
const group = (key: string, bodies: Body[], loose = false): Group => ({ key, loose, bodies, tag: { w: 90, h: 26 } })
/** A project of n: a leader and the others it started. */
const team = (key: string, n: number, mood: Mood = 'busy') =>
  group(key, Array.from({ length: n }, (_, i) => body(`${key}-${i}`, { leader: i === 0, parent: i ? `${key}-0` : null, mood })))

describe('where the familiars of one group stand', () => {
  it('puts the leader in the middle cell and each one beside whoever started it', () => {
    const list = [
      body('lead', { leader: true }), body('a', { parent: 'lead' }), body('b', { parent: 'lead' }),
      body('a1', { parent: 'a' }), body('a2', { parent: 'a' }), body('b1', { parent: 'b' }),
    ]
    const slots: Record<string, string> = {}
    const at = Object.fromEntries(placeMembers(group('p', list), null, slots).map(s => [s.id, s]))
    expect(slots.lead).toBe('0,0')
    for (const m of list) if (m.parent) expect(dist(at[m.id]!, at[m.parent]!)).toBeLessThanOrEqual(1.05)
  })

  it('takes one cell for each, all touching: the area grows with how many there are', () => {
    for (const n of [1, 2, 5, 9, 14]) {
      const spots = placeMembers(team('p', n), null, {})
      const keys = new Set(spots.map(s => `${s.x},${s.y}`))
      expect(keys.size).toBe(n)
      // Every one touches another (no one stands apart).
      if (n > 1) for (const s of spots) expect(spots.some(o => o !== s && dist(o, s) <= 1.05)).toBe(true)
    }
  })

  it('lays those asleep last, beside each other', () => {
    const list = [
      body('lead', { leader: true, mood: 'busy' }), body('z1', { parent: 'lead', mood: 'sleeping' }), body('a', { parent: 'lead' }),
      body('z2', { parent: 'lead', mood: 'sleeping' }), body('b', { parent: 'lead' }),
    ]
    expect(memberOrder(list).map(m => m.id)).toEqual(['lead', 'a', 'b', 'z1', 'z2'])
    const at = Object.fromEntries(placeMembers(group('p', list), null, {}).map(s => [s.id, s]))
    expect(dist(at.z1!, at.z2!)).toBeLessThanOrEqual(1.05)
  })

  it('keeps the cells they stood in when one comes or goes', () => {
    const slots: Record<string, string> = {}
    placeMembers(team('p', 4), null, slots)
    const before = { ...slots }
    const more = team('p', 5)
    placeMembers(more, null, slots)
    for (const id of Object.keys(before)) expect(slots[id]).toBe(before[id])
  })

  it('moves the one whose question is open to the edge, its bubble hanging outwards', () => {
    const g = team('p', 7)
    const mid = placeMembers(g, null, {}).find(s => s.x === 0 && s.y === 0)!
    const asking = g.bodies.find(b => b.id === mid.id)!
    const spots = placeMembers(g, asking.id, {})
    const cx = spots.reduce((a, s) => a + s.x, 0) / spots.length
    const me = spots.find(s => s.id === asking.id)!
    const side = me.x >= cx ? 1 : -1
    // Nobody stands further out on its side.
    expect(spots.every(s => side * (s.x - me.x) <= 0.2)).toBe(true)
  })
})

describe('the whole colony', () => {
  const daily = () => [team('album', 4), team('move', 2), team('weekly', 1, 'sleeping'), group('loose', [body('l', { mood: 'idle' })], true)]

  it('comes out the same for the same familiars', () => {
    const a = arrange({ groups: daily(), W: 1040, H: 600, ask: null }, newMemory())
    const b = arrange({ groups: daily(), W: 1040, H: 600, ask: null }, newMemory())
    expect(a.cats).toEqual(b.cats)
  })

  it('lets no two groups crowd each other: their familiars stay two radii apart', () => {
    const L = arrange({ groups: [...daily(), team('a', 3), team('b', 5, 'idle'), team('c', 2, 'waiting')], W: 1040, H: 600, ask: null }, newMemory())
    for (let i = 0; i < L.clusters.length; i += 1) for (let j = i + 1; j < L.clusters.length; j += 1) {
      const hit = squeeze(L.clusters[i]!, L.clusters[j]!)
      expect(hit?.worst ?? 0).toBeLessThan(1e-3)
    }
    for (const a of L.cats) for (const b of L.cats) {
      if (a.group !== b.group) expect(Math.hypot(a.x - b.x, a.y - b.y) / L.s).toBeGreaterThan(2 * MEMBER_R - 1e-3)
    }
  })

  it('fills most of the canvas, draws familiars between 72 and 160 pixels, and a leader a tenth larger', () => {
    const L = arrange({ groups: daily(), W: 1040, H: 600, ask: null }, newMemory())
    expect(L.s).toBeGreaterThanOrEqual(MIN_PX)
    expect(L.s).toBeLessThanOrEqual(MAX_PX)
    const xs = L.cats.map(c => c.x), ys = L.cats.map(c => c.y)
    const spanX = (Math.max(...xs) - Math.min(...xs) + L.s) / L.W
    const spanY = (Math.max(...ys) - Math.min(...ys) + L.s) / L.H
    expect(Math.max(spanX, spanY)).toBeGreaterThan(0.6)
    for (const c of L.cats) {
      expect(c.x - c.size / 2).toBeGreaterThanOrEqual(0)
      expect(c.x + c.size / 2).toBeLessThanOrEqual(L.W)
    }
    const lead = L.cats.find(c => c.id === 'album-0')!
    const other = L.cats.find(c => c.id === 'album-1')!
    expect(lead.lead).toBe(true)
    expect(lead.size / other.size).toBeCloseTo(Math.min(MAX_PX, L.s * LEAD_K) / L.s, 5)
  })

  it('draws a lone familiar large in the middle, and many smaller but never below 72 where they fit', () => {
    const one = arrange({ groups: [group('loose', [body('x')], true)], W: 1040, H: 600, ask: null }, newMemory())
    expect(one.cats[0]!.size).toBe(MAX_PX)
    expect(Math.abs(one.cats[0]!.x - 520)).toBeLessThan(40)
    const many = arrange({ groups: Array.from({ length: 8 }, (_, i) => team(`p${i}`, 3)), W: 1040, H: 760, ask: null }, newMemory())
    expect(many.s).toBeGreaterThanOrEqual(MIN_PX)
    expect(many.s).toBeLessThan(MAX_PX)
    // Where they do not fit at 72 (the canvas then grows higher, ColonyCanvas.vue), smaller, never below the floor.
    const tight = arrange({ groups: Array.from({ length: 8 }, (_, i) => team(`p${i}`, 3)), W: 600, H: 400, ask: null }, newMemory())
    expect(tight.s).toBeLessThan(MIN_PX)
    expect(tight.s).toBeGreaterThanOrEqual(FLOOR_PX)
  })

  it('pulls the group that waits for the user to the middle and lets those asleep go to the side', () => {
    const groups = [team('asleep1', 2, 'sleeping'), team('asleep2', 2, 'sleeping'), team('asks', 3, 'waiting'), team('busy', 3), team('idle', 2, 'idle')]
    for (const order of [groups, groups.slice().reverse()]) {
      const L = arrange({ groups: order, W: 1040, H: 600, ask: null }, newMemory())
      // From the middle of the colony: the outermost group is one asleep, and those asleep are further out than the one that waits.
      const all = { x: L.cats.reduce((a, c) => a + c.x, 0) / L.cats.length, y: L.cats.reduce((a, c) => a + c.y, 0) / L.cats.length }
      const far = Object.fromEntries(L.groups.map(g => [g.key, Math.hypot(
        g.cats.reduce((a, c) => a + c.x, 0) / g.cats.length - all.x, g.cats.reduce((a, c) => a + c.y, 0) / g.cats.length - all.y,
      )]))
      const outermost = Object.entries(far).sort((a, b) => b[1] - a[1])[0]![0]
      expect(outermost.startsWith('asleep')).toBe(true)
      expect(far.asks!).toBeLessThan((far.asleep1! + far.asleep2!) / 2)
    }
  })

  it('once the user moved a group, keeps the scale and gives way around the group moved last', () => {
    const memory = newMemory()
    const groups = daily()
    const L0 = arrange({ groups, W: 1040, H: 600, ask: null }, memory)
    memory.manual = { s: L0.s, mx: L0.mx, my: L0.my }
    // The album is put right onto the "move" group.
    const target = memory.pos.move!
    memory.pos.album = { x: target.x + 0.3, y: target.y }
    memory.hot = 'album'
    const L1 = arrange({ groups, W: 1040, H: 600, ask: null }, memory)
    expect(L1.s).toBe(L0.s)
    // The group moved last does not give way (within rounding).
    expect(memory.pos.album!.x).toBeCloseTo(target.x + 0.3, 3)
    expect(memory.pos.album!.y).toBeCloseTo(target.y, 3)
    for (let i = 0; i < L1.clusters.length; i += 1) for (let j = i + 1; j < L1.clusters.length; j += 1) {
      expect(squeeze(L1.clusters[i]!, L1.clusters[j]!)?.worst ?? 0).toBeLessThan(1e-3)
    }
  })

  it('draws the groups smaller where the window got too narrow for them as the user left them, and only then', () => {
    const memory = newMemory()
    const groups = [group('p', [body('L', { leader: true }), body('a', { parent: 'L' }), body('b', { parent: 'L' })])]
    const L0 = arrange({ groups, W: 1400, H: 700, ask: null }, memory)
    expect(L0.s).toBeGreaterThan(130)
    memory.manual = { s: L0.s, mx: L0.mx, my: L0.my, h: 700 }
    memory.hot = 'p'
    // The same size again: the scale stays.
    expect(arrange({ groups, W: 1400, H: 700, ask: null }, memory).s).toBe(L0.s)
    const L1 = arrange({ groups, W: 390, H: 700, ask: null }, memory)
    expect(L1.s).toBeLessThan(L0.s)
    expect(L1.s).toBeGreaterThanOrEqual(FLOOR_PX)
    for (const c of L1.cats) {
      expect(c.x - c.size / 2).toBeGreaterThanOrEqual(-1)
      expect(c.x + c.size / 2).toBeLessThanOrEqual(391)
    }
  })

  it('draws the groups smaller where a group grew too wide for the canvas, though the canvas kept its size', () => {
    const memory = newMemory()
    const one = [group('p', [body('L', { leader: true })])]
    const L0 = arrange({ groups: one, W: 390, H: 700, ask: null }, memory)
    memory.manual = { s: L0.s, mx: L0.mx, my: L0.my, h: 700 }
    memory.hot = 'p'
    arrange({ groups: one, W: 390, H: 700, ask: null }, memory)
    // Three it started join it: a row three wide, wider than the canvas at the scale one alone was drawn at.
    const four = [group('p', [body('L', { leader: true }), body('a', { parent: 'L' }), body('b', { parent: 'L' }), body('c', { parent: 'L' })])]
    const L1 = arrange({ groups: four, W: 390, H: 700, ask: null }, memory)
    for (const c of L1.cats) {
      expect(c.x - c.size * 0.34).toBeGreaterThanOrEqual(0)
      expect(c.x + c.size * 0.34).toBeLessThanOrEqual(390)
    }
  })

  it('works the scale out anew where room for the bubble is kept or no longer, though the canvas kept its size', () => {
    const memory = newMemory()
    const groups = [group('p', [body('L', { leader: true }), body('a', { parent: 'L' }), body('b', { parent: 'L' })])]
    const L0 = arrange({ groups, W: 1400, H: 700, ask: null }, memory)
    memory.manual = { s: L0.s, mx: L0.mx, my: L0.my, h: 700 }
    memory.hot = 'p'
    const ask = { id: 'a', w: 300, h: 260, place: 'below' as const }
    const withBubble = arrange({ groups, W: 390, H: 700, ask }, memory)
    // The question answered: no room kept for the bubble any more, and the colony is drawn as large as it fits.
    const without = arrange({ groups, W: 390, H: 700, ask: null }, memory)
    expect(without.s).toBeGreaterThan(withBubble.s + 1)
  })

  it('keeps every group inside the canvas while giving way', () => {
    const memory = newMemory()
    const groups = daily()
    const L0 = arrange({ groups, W: 1040, H: 600, ask: null }, memory)
    const placed = new Map(groups.map(g => [g.key, placeMembers(g, null, memory.slots)] as const))
    const clusters = buildClusters(groups, placed, L0.s, null)
    memory.pos.album = { ...toWorld(L0, { x: 30, y: 30 }) }
    memory.hot = 'album'
    settleManual(clusters, 1040, 600, L0.s, L0.mx, L0.my, memory)
    const L = { ...L0 }
    for (const c of clusters) for (const sp of c.spots) {
      const p = toPx(L, { x: c.o.x + sp.x, y: c.o.y + sp.y })
      expect(p.x).toBeGreaterThan(0)
      expect(p.x).toBeLessThan(1040)
      expect(p.y).toBeGreaterThan(0)
      expect(p.y).toBeLessThan(600)
    }
  })
})

describe('many groups on one canvas', () => {
  /** Each group's pad at rest as a polygon (pixels), drawn as the canvas draws it. */
  function padPolygons(L: ReturnType<typeof arrange>) {
    const out = new Map<string, Array<[number, number]>>()
    for (const g of L.groups) {
      const { cx, cy, base } = padRest(g.cats, L.s)
      const r = new Float64Array(PAD_N)
      padTarget(padCircles(g.cats, L.s, cx, cy), base * PAD_R * 0.9, padShape(g.key), r)
      out.set(g.key, Array.from(r, (v, i) => [cx + COS[i]! * v, cy + SIN[i]! * v] as [number, number]))
    }
    return out
  }
  const inside = ([x, y]: [number, number], poly: Array<[number, number]>) => {
    let hit = false
    for (let i = 0, j = poly.length - 1; i < poly.length; j = i, i += 1) {
      const [xi, yi] = poly[i]!, [xj, yj] = poly[j]!
      if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) hit = !hit
    }
    return hit
  }
  const crowd = () => Array.from({ length: 12 }, (_, i) => ({ ...team(`p${i}`, 1 + (i % 4), (['busy', 'idle', 'sleeping', 'waiting'] as Mood[])[i % 4]), tag: { w: 128, h: 30 } }))

  it('keeps the gap between their pads, and no tag on another group’s pad', () => {
    for (const [W, H] of [[1040, 626], [1040, 783], [504, 900]] as const) {
      const L = arrange({ groups: crowd(), W, H, ask: null }, newMemory())
      const pads = padPolygons(L)
      for (const [a, pa] of pads) {
        for (const [b, pb] of pads) {
          if (a === b) continue
          expect(pa.filter(pt => inside(pt, pb)).length, `${a} on ${b} at ${W}x${H}`).toBe(0)
        }
        // Corners and middle of every other group's tag (laid out 128 × 30) stay off this pad.
        for (const g of L.groups) {
          if (g.key === a) continue
          const { x, y } = g.tagAt
          for (const corner of [[x - 64, y - 15], [x + 64, y - 15], [x - 64, y + 15], [x + 64, y + 15], [x, y]] as Array<[number, number]>) {
            expect(inside(corner, pa), `tag of ${g.key} on pad of ${a} at ${W}x${H}`).toBe(false)
          }
        }
      }
    }
  })

  it('on a narrow canvas gives the bubble room under the group that asks, and never covers the one that asks', () => {
    const groups = [team('asks', 4, 'busy'), team('b', 3), team('c', 2, 'idle'), team('d', 1, 'sleeping')]
    const ask = { id: 'asks-2', w: 278, h: 150, place: 'below' as const }
    const L = arrange({ groups, W: 294, H: 900, ask }, newMemory())
    const spot = placeBubble(L, { w: 278, h: 150 }, new Map(groups.map(g => [g.key, g.tag] as const)))!
    expect(spot.side).toBe(2)
    for (const c of L.cats) {
      // The body of each familiar (as hit tests take it) is not under the bubble.
      const covers = c.x + c.size * 0.36 > spot.x && c.x - c.size * 0.36 < spot.x + 278 && c.y + c.size * 0.3 > spot.y && c.y - c.size * 0.32 < spot.y + 150
      expect(covers, c.id).toBe(false)
    }
  })

  it("goes past the end of its group's tag where a tag of long words reaches under every place beside the familiar", () => {
    const groups = [{ ...team('a', 5), tag: { w: 360, h: 26 } }, team('b', 3), team('c', 2), team('d', 2)].map((g, i) => (i ? { ...g, tag: { w: 170, h: 26 } } : g))
    const size = { w: 280, h: 310 }
    const L = arrange({ groups, W: 988, H: 590, ask: { id: 'a-1', ...size, place: 'side' } }, newMemory())
    const spot = placeBubble(L, size, new Map(groups.map(g => [g.key, g.tag] as const)))!
    const covered = L.groups.filter((g) => {
      const { w, h } = groups.find(each => each.key === g.key)!.tag
      return spot.x < g.tagAt.x + w / 2 && spot.x + size.w > g.tagAt.x - w / 2 && spot.y < g.tagAt.y + h / 2 && spot.y + size.h > g.tagAt.y - h / 2
    })
    expect(covered.map(g => g.key)).toEqual([])
  })

  it('stacks groups vertically without side-by-side jams when a narrow canvas grows taller', () => {
    const narrowCrowd = (prefix: string, tagA: number, tagC: number): Group[] => [
      {
        key: `project:${prefix}A`, loose: false,
        bodies: [body('one', { mood: 'waiting' }), body('a1', { mood: 'busy' }), body('a2', { mood: 'idle' })],
        tag: { w: tagA, h: 26 },
      },
      {
        key: `project:${prefix}B`, loose: false,
        bodies: [body('b0', { leader: true, mood: 'busy' }), body('b1', { mood: 'busy' }), body('b2', { mood: 'sleeping' })],
        tag: { w: 77, h: 26 },
      },
      {
        key: `project:${prefix}C`, loose: false,
        bodies: [body('c0', { mood: 'idle' }), body('c1', { mood: 'busy' })],
        tag: { w: tagC, h: 26 },
      },
      {
        key: `project:${prefix}D`, loose: false,
        bodies: [body('d0', { mood: 'sleeping' })],
        tag: { w: 83, h: 26 },
      },
    ]
    // Covers both the Linux font tag-width case (project:A tag 122px) and keys that previously jammed beside the below bubble.
    for (const [prefix, tagA, tagC, W, room] of [
      ['', 122, 78, 294, 512],
      ['', 126, 77, 294, 460],
      ['s1_', 113, 69, 320, 460],
      ['s1_', 126, 77, 264, 460],
      ['s2_', 113, 69, 284, 460],
    ] as const) {
      const groups = narrowCrowd(prefix, tagA, tagC)
      const bw = Math.min(280, Math.max(160, W - 16))
      const L = workOut({ groups, W, room, ask: { id: 'one', w: bw, h: 119, place: 'below' } }, newMemory())
      // Not crushed to the floor or trapped near 40px by the shorter canvas's stale sEst fixed point.
      expect(L.s, `${prefix}@${W}`).toBeGreaterThan(50)
      for (let i = 0; i < L.clusters.length; i += 1) for (let j = i + 1; j < L.clusters.length; j += 1) {
        expect(squeeze(L.clusters[i]!, L.clusters[j]!)?.worst ?? 0, `${prefix}@${W}`).toBeLessThan(1e-3)
      }
      for (const c of L.cats) {
        expect(c.x - c.size / 2, `${prefix}@${W}:${c.id} left`).toBeGreaterThanOrEqual(-1)
        expect(c.x + c.size / 2, `${prefix}@${W}:${c.id} right`).toBeLessThanOrEqual(L.W + 1)
        expect(c.y - c.size * BODY_Y, `${prefix}@${W}:${c.id} top`).toBeGreaterThanOrEqual(-1)
        expect(c.y + c.size * (1 - BODY_Y), `${prefix}@${W}:${c.id} bottom`).toBeLessThanOrEqual(L.H + 1)
      }
    }
  })
})

describe('carried on from one layout to the next', () => {
  /** Projects of one to five, some busy, some idle, some asleep, with names short and long. */
  const some = (n: number, seed = 0) => Array.from({ length: n }, (_, i) => ({
    ...team(`p${i}`, 1 + (((i + seed) * 7 + 3) % 5), (['busy', 'idle', 'sleeping'] as Mood[])[(i + seed) % 3]), tag: { w: 60 + (((i + seed) * 37) % 90), h: 26 },
  }))
  const step = (groups: Group[], memory: Memory, W = 1040, room = 626) => workOut({ groups, W, room, ask: null }, memory)
  const spots = (L: ReturnType<typeof arrange>) => new Map(L.cats.map(c => [c.id, c]))
  /** How far, in familiars, those in both moved (not counting the group `but`). */
  const moved = (a: ReturnType<typeof arrange>, b: ReturnType<typeof arrange>, but = '') => {
    const now = spots(b)
    return Math.max(...a.cats.filter(c => c.group !== but && now.has(c.id)).map(c => Math.hypot(now.get(c.id)!.x - c.x, now.get(c.id)!.y - c.y))) / a.s
  }
  const sound = (L: ReturnType<typeof arrange>) => {
    for (let i = 0; i < L.clusters.length; i += 1) for (let j = i + 1; j < L.clusters.length; j += 1) {
      expect(squeeze(L.clusters[i]!, L.clusters[j]!)?.worst ?? 0, `${L.clusters[i]!.key} on ${L.clusters[j]!.key}`).toBeLessThan(1e-3)
    }
    for (const c of L.cats) {
      expect(c.x - c.size / 2, c.id).toBeGreaterThanOrEqual(0)
      expect(c.x + c.size / 2, c.id).toBeLessThanOrEqual(L.W)
      expect(c.y - c.size * 0.6, c.id).toBeGreaterThanOrEqual(0)
      expect(c.y + c.size * 0.4, c.id).toBeLessThanOrEqual(L.H)
    }
  }

  it('leaves everyone where they are when nothing changed, or only how someone stands', () => {
    for (const n of [2, 4, 5, 6, 8, 12]) for (const seed of [0, 1, 2, 3]) for (const [W, room] of [[1040, 626], [800, 460]] as const) {
      const memory = newMemory()
      const groups = some(n, seed)
      const L = step(groups, memory, W, room)
      expect(moved(L, step(groups, memory, W, room)), `${n} projects at ${W}, the same again`).toBeLessThan(0.01)
      const waits = groups.map((g, i) => (i === 1 ? { ...g, bodies: g.bodies.map(b => ({ ...b, mood: 'waiting' as Mood })) } : g))
      const M = step(waits, memory, W, room)
      expect(moved(L, M), `${n} projects at ${W}, one waits for the user`).toBeLessThan(0.01)
      expect(M.H).toBe(L.H)
    }
  })

  it('makes room for one that joins a group: the others give way a little, crowd nobody and stay on the canvas', () => {
    for (const n of [4, 8, 12]) {
      const memory = newMemory()
      const groups = some(n)
      let L = step(groups, memory)
      for (let i = 0; i < n; i += 1) {
        groups[i] = { ...groups[i]!, bodies: [...groups[i]!.bodies, body(`p${i}-new`, { parent: `p${i}-0` })] }
        const M = step(groups, memory)
        expect(moved(L, M, `p${i}`), `${n} projects, one joins the ${i}th`).toBeLessThan(2)
        sound(M)
        L = M
      }
    }
  })

  it('finds a new group a place of its own, and grows the canvas rather than draw them too small', () => {
    const memory = newMemory()
    const groups = some(5)
    let L = step(groups, memory, 800, 460)
    for (let n = 5; n < 14; n += 1) {
      groups.push(team(`more${n}`, 2 + (n % 3)))
      L = step(groups, memory, 800, 460)
      sound(L)
      expect(L.s, `${n + 1} projects`).toBeGreaterThan(MIN_PX - 1)
    }
    expect(L.H).toBeGreaterThan(460)
    // Most of them gone again: the canvas is no higher than it has to be.
    const few = step(groups.slice(0, 3), memory, 800, 460)
    sound(few)
    expect(few.H).toBe(460)
    expect(few.s).toBeGreaterThan(L.s)
  })

  it('leaves a group in the user’s hand where it is and the scale as it is, whoever comes or grows meanwhile', () => {
    const pinned = new Set(['p1'])
    const held = (groups: Group[], memory: Memory, W = 1040) => workOut({ groups, W, room: 626, ask: null, pinned }, memory)
    const its = (L: ReturnType<typeof arrange>) => L.cats.filter(c => c.group === 'p1')
    // Far more come at once than there were (without one in hand: laid out anew).
    let memory = newMemory()
    let L = step(some(3), memory)
    const many = [...some(3), ...Array.from({ length: 6 }, (_, i) => team(`more${i}`, 3))]
    const M = held(many, memory)
    expect(its(M)).toEqual(its(L))
    expect(M.s).toBe(L.s)
    expect(step(many, memory).s).toBeLessThan(L.s)
    // Those beside it grow: they give way, it does not.
    memory = newMemory()
    const groups = some(6)
    L = step(groups, memory)
    const grown = groups.map(g => (g.key === 'p1' ? g : { ...g, bodies: [...g.bodies, ...[0, 1, 2].map(i => body(`${g.key}-new${i}`, { parent: `${g.key}-0` }))] }))
    const N = held(grown, memory)
    for (const [i, c] of its(N).entries()) expect(Math.hypot(c.x - its(L)[i]!.x, c.y - its(L)[i]!.y)).toBeLessThan(0.5)
    for (let i = 0; i < N.clusters.length; i += 1) for (let j = i + 1; j < N.clusters.length; j += 1) {
      expect(squeeze(N.clusters[i]!, N.clusters[j]!)?.worst ?? 0).toBeLessThan(1e-3)
    }
  })

  it('moves neither of two groups in hand though they come to crowd each other; let go, they part', () => {
    const grow = (g: Group) => ({ ...g, bodies: [...g.bodies, ...Array.from({ length: 8 }, (_, i) => body(`${g.key}-new${i}`, { parent: `${g.key}-0` }))] })
    for (const manual of [false, true]) {
      const memory = newMemory()
      const groups = some(6)
      const L = step(groups, memory)
      if (manual) memory.manual = { s: L.s, mx: L.mx, my: L.my, h: L.H }
      // A canvas wide enough that no edge moves them, drawn as large.
      const held = (list: Group[], pinned?: Set<string>) => manual
        ? arrange({ groups: list, W: 2600, H: 1800, ask: null, pinned }, memory)
        : workOut({ groups: list, W: 1040, room: 626, ask: null, pinned }, memory)
      const pairs = L.clusters.flatMap((a, i) => L.clusters.slice(i + 1).map(b => ({ a: a.key, b: b.key, gap: gapBetween(a, b).gap })))
      const { a, b } = pairs.sort((x, y) => x.gap - y.gap)[0]!
      const before = { a: { ...memory.pos[a]! }, b: { ...memory.pos[b]! } }
      const grown = groups.map(g => (g.key === a || g.key === b ? grow(g) : g))
      // The group moved last is in nobody's hand: it gives way to those that are.
      memory.hot = pairs.find(p => p.a === a && p.b !== b)!.b
      const crowd = (M: ReturnType<typeof arrange>, x: string, y: string) =>
        squeeze(M.clusters.find(c => c.key === x)!, M.clusters.find(c => c.key === y)!)?.worst ?? 0
      const M = held(grown, new Set([a, b]))
      const label = manual ? 'moved before' : 'as worked out'
      expect(dist(memory.pos[a]!, before.a), label).toBeLessThan(1e-5)
      expect(dist(memory.pos[b]!, before.b), label).toBeLessThan(1e-5)
      expect(crowd(M, a, b), label).toBeGreaterThan(0.1)
      for (const { key } of M.clusters) if (key !== a && key !== b) for (const other of [a, b]) expect(crowd(M, key, other), `${label}: ${key} on ${other}`).toBeLessThan(1e-3)
      // One let go: it gives way to the one still held.
      const one = held(grown, new Set([a]))
      expect(dist(memory.pos[a]!, before.a), label).toBeLessThan(1e-3)
      expect(crowd(one, a, b), label).toBeLessThan(1e-3)
    }
  })

  it('is laid out anew rather than drawn too small where a group outgrew a narrow canvas', () => {
    for (const seed of [0, 1]) {
      const memory = newMemory()
      const groups = some(6, seed)
      let before = step(groups, memory, 640, 460).s
      for (let round = 0; round < 2; round += 1) for (let i = 0; i < groups.length; i += 1) {
        groups[i] = { ...groups[i]!, bodies: [...groups[i]!.bodies, body(`p${i}-new${round}`, { parent: `p${i}-0` })] }
        const slots = { ...memory.slots }
        const L = step(groups, memory, 640, 460)
        sound(L)
        // Where they were at 72 and would be laid out afresh (each group's members standing as they do), they still are.
        const afresh = step(groups, { ...newMemory(), slots }, 640, 460).s
        if (Math.min(before, afresh) > MIN_PX - 0.5) expect(L.s, `seed ${seed}, round ${round}, group ${i}`).toBeGreaterThan(MIN_PX - 0.5)
        before = L.s
      }
    }
  })

  it('is laid out anew in a canvas of quite another shape, and not while the window changes a little', () => {
    const wide = (L: ReturnType<typeof arrange>) => {
      const ys = L.cats.map(c => c.y), xs = L.cats.map(c => c.x)
      return (Math.max(...xs) - Math.min(...xs)) / (Math.max(...ys) - Math.min(...ys))
    }
    const memory = newMemory()
    const groups = some(8)
    const tall = step(groups, memory, 560, 900)
    sound(tall)
    expect(wide(tall)).toBeLessThan(1)
    const slots = { ...memory.slots }
    const L = step(groups, memory, 1200, 626)
    sound(L)
    // As if first shown there.
    expect(moved(L, step(groups, { ...newMemory(), slots }, 1200, 626))).toBeLessThan(0.01)
    expect(wide(L)).toBeGreaterThan(1.2)
    expect(L.H).toBe(626)
    // A little narrower, step by step, as where the window's edge is dragged: nobody changes places.
    let last = L
    for (const W of [1180, 1160, 1140, 1120]) {
      const M = step(groups, memory, W, 626)
      expect(moved(last, M), `${W} wide`).toBeLessThan(0.3)
      last = M
    }
  })
})

describe('the pad under a group', () => {
  it('reaches past every member all round, and is drawn as one closed curve', () => {
    const circles = [0, 0, 50, 90, 10, 50, -60, 40, 50]
    const out = new Float64Array(PAD_N)
    padTarget(circles, 40, null, out)
    for (let k = 0; k < circles.length; k += 3) {
      for (let i = 0; i < PAD_N; i += 1) {
        // Along each ray, the pad reaches at least as far as the member's own circle does.
        const along = circles[k]! * COS[i]! + circles[k + 1]! * SIN[i]!
        const perp2 = circles[k]! ** 2 + circles[k + 1]! ** 2 - along ** 2
        if (perp2 < circles[k + 2]! ** 2) expect(out[i]).toBeGreaterThanOrEqual(along + Math.sqrt(circles[k + 2]! ** 2 - perp2) - 1e-6)
      }
    }
    const xs = Array.from(out, (r, i) => COS[i]! * r), ys = Array.from(out, (r, i) => SIN[i]! * r)
    const d = ringPath(xs, ys)
    expect(d.startsWith('M')).toBe(true)
    expect(d.endsWith('Z')).toBe(true)
    expect(d.split('C').length - 1).toBe(PAD_N)
  })

  it('keeps its own irregular outline outside every member, also a single one in the middle', () => {
    for (const circles of [[0, 0, 50], [0, 0, 50, 90, 10, 50, -60, 40, 50]]) {
      for (const key of ['project:Blog', 'project:搬家清单', 'channels', 'loose']) {
        const out = new Float64Array(PAD_N)
        padTarget(circles, 40, padShape(key), out)
        for (let k = 0; k < circles.length; k += 3) {
          for (let i = 0; i < PAD_N; i += 1) {
            const along = circles[k]! * COS[i]! + circles[k + 1]! * SIN[i]!
            const perp2 = circles[k]! ** 2 + circles[k + 1]! ** 2 - along ** 2
            if (perp2 < circles[k + 2]! ** 2) expect(out[i]).toBeGreaterThanOrEqual(along + Math.sqrt(circles[k + 2]! ** 2 - perp2) - 1e-6)
          }
        }
      }
    }
  })

  it('follows a step with a spring that overshoots a little and settles where it is told', () => {
    const r = new Float64Array([10]), v = new Float64Array([0]), tgt = new Float64Array([20])
    const c = 2 * FEEL.SPRING_ZETA * Math.sqrt(FEEL.SPRING_K)
    let peak = 0
    let moving = true
    for (let i = 0; i < 240 && moving; i += 1) {
      moving = integrate(r, v, tgt, 1 / 60, false, FEEL.SPRING_K, c)
      peak = Math.max(peak, r[0]!)
    }
    expect(peak).toBeGreaterThan(20.5)
    expect(peak).toBeLessThan(22)
    expect(moving).toBe(false)
    expect(r[0]).toBe(20)
  })
})

describe('where a group gathers after a drag', () => {
  const four = (held: string[], lead = 'L') => ['L', 'a', 'b', 'c'].map(id => ({ id, kind: id === lead ? 'lead' as const : 'member' as const, held: held.includes(id) }))

  it('weighs a leader 3, everyone else 1, one dragged away 0.4, two 3 each, more up to 7, a dragged leader seven times the rest', () => {
    expect(Object.fromEntries(sayWeights(four([])))).toEqual({ L: 3, a: 1, b: 1, c: 1 })
    expect(sayWeights(four(['a'])).get('a')).toBe(FEEL.SAY.heldOne)
    expect(sayWeights(four(['a', 'b'])).get('a')).toBe(FEEL.SAY.heldMany)
    expect(sayWeights(four(['a', 'b', 'c'])).get('c')).toBe(FEEL.SAY.heldMany + FEEL.SAY.heldStep)
    const many = Array.from({ length: 9 }, (_, i) => ({ id: `m${i}`, kind: 'member' as const, held: true }))
    expect(sayWeights(many).get('m0')).toBe(FEEL.SAY.heldCap)
    const lead = sayWeights(four(['L']))
    expect(lead.get('L')).toBe(FEEL.SAY.leadHeld * 3)
  })

  /** How far a group of four (leader in the middle) moves, as a share of how far the dragged ones were taken. */
  function share(held: string[]) {
    const L = { s: 100, mx: 0, my: 0, W: 1000, H: 600 } as never
    const cells = [{ id: 'L', x: 0, y: 0 }, { id: 'a', x: 1, y: 0 }, { id: 'b', x: -1, y: 0 }, { id: 'c', x: 0.5, y: 0.8 }]
    const at = new Map(cells.map(c => [c.id, toPx(L, { x: c.x + (held.includes(c.id) ? 3 : 0), y: c.y })] as const))
    const say = sayWeights(four(held))
    return gatherAt(L, cells, at, say)!.o.x / 3
  }

  it('counts one that only just came (standing nowhere yet) on neither side of the weighing', () => {
    const L = { s: 100, mx: 0, my: 0, W: 1000, H: 600 } as never
    const cells = [{ id: 'L', x: 0, y: 0 }, { id: 'a', x: 1, y: 0 }, { id: 'new', x: -1, y: 0 }]
    const at = new Map([['L', toPx(L, { x: 2, y: 0 })], ['a', toPx(L, { x: 3, y: 0 })]] as const)
    const say = sayWeights([{ id: 'L', kind: 'lead', held: false }, { id: 'a', kind: 'member', held: false }])
    // Where the two standing are is where their own cells come to lie: the group moves by exactly 2.
    expect(gatherAt(L, cells, at, say)!.o.x).toBeCloseTo(2, 6)
  })

  it('hardly moves for one light one (it walks back), follows two, and goes with a dragged leader', () => {
    expect(share(['a'])).toBeLessThan(0.1)
    expect(share(['a', 'b'])).toBeGreaterThan(0.5)
    expect(share(['a', 'b'])).toBeLessThan(0.7)
    expect(share(['L'])).toBeGreaterThan(0.85)
  })
})

describe('a group let go near another', () => {
  const pair = (gap: number) => {
    const groups = [group('a', [body('a1')], true), group('b', [body('b1')], true)]
    const placed = new Map(groups.map(g => [g.key, placeMembers(g, null, {})] as const))
    // Tags far away from both, so only the familiars count.
    const [a, b] = buildClusters(groups, placed, 100, null).map(c => ({ ...c, pts: c.pts.slice(0, 1) }))
    a!.o = { x: 0, y: 0 }
    b!.o = { x: 2 * MEMBER_R + gap, y: 0 }
    return [a!, b!] as const
  }

  it('moves up against it when the gap is at most 1.6 bodies', () => {
    const [a, b] = pair(1.2)
    const shift = snapShift(a, [b])!
    expect(shift.to).toBe('b')
    expect(shift.dx).toBeCloseTo(1.2, 3)
    a.o = { x: a.o.x + shift.dx, y: a.o.y + shift.dy }
    expect(gapBetween(a, b).gap).toBeCloseTo(0, 3)
  })

  it('moves up against one near it though it stands against another already', () => {
    const groups = [group('a', [body('a1')], true), group('b', [body('b1')], true), group('c', [body('c1')], true)]
    const placed = new Map(groups.map(g => [g.key, placeMembers(g, null, {})] as const))
    const [a, b, c] = buildClusters(groups, placed, 100, null).map(cl => ({ ...cl, pts: cl.pts.slice(0, 1) }))
    a!.o = { x: 0, y: 0 }
    // b touches a on its left; c is 1 body off on its right.
    b!.o = { x: -2 * MEMBER_R, y: 0 }
    c!.o = { x: 2 * MEMBER_R + 1, y: 0 }
    const shift = snapShift(a!, [b!, c!])
    expect(shift?.to).toBe('c')
    expect(shift!.dx).toBeCloseTo(1, 3)
  })

  it('stays where it was let go further away, or where it overlaps one already', () => {
    const [far, farOther] = pair(FEEL.SNAP + 0.3)
    expect(snapShift(far, [farOther])).toBeNull()
    const [over, overOther] = pair(-0.2)
    expect(snapShift(over, [overOther])).toBeNull()
  })
})

describe('where the groups are kept by the host', () => {
  it('keys each group with a prefix of its own, never longer than the host keeps', () => {
    expect(placeKey('project:Blog')).toBe(`${PLACE_PREFIX}project:Blog`)
    const long = `project:${'很长的项目名'.repeat(40)}`
    const key = placeKey(long)
    expect(key.length).toBeLessThanOrEqual(PLACE_KEY_MAX)
    expect(isPlaceKey(key)).toBe(true)
    expect(placeKey(long)).toBe(key)
    expect(placeKey(`${long}二`)).not.toBe(key)
    // As the host keeps it: no white space at either end.
    expect(placeKey('project:Blog ')).toBe(`${PLACE_PREFIX}project:Blog`)
  })

  it('never cuts a key between the two halves of a character beyond the basic plane', () => {
    // A run of such characters, so the cut falls inside it, on either half, whatever the length of the hash.
    for (let n = 70; n < 110; n += 1) {
      const key = placeKey(`project:${'a'.repeat(n)}${'😀'.repeat(40)}`)
      expect(key.length).toBeLessThanOrEqual(PLACE_KEY_MAX)
      // Each half of such a character is followed (or preceded) by its other half: none stands alone.
      for (let i = 0; i < key.length; i += 1) {
        const c = key.charCodeAt(i)
        if (c >= 0xD800 && c <= 0xDBFF) { expect(key.charCodeAt(i + 1)).toBeGreaterThanOrEqual(0xDC00); i += 1 } else expect(c >= 0xDC00 && c <= 0xDFFF).toBe(false)
      }
    }
  })

  it('reads only its own keys, never the spots the old colony kept per familiar', () => {
    const read = placesOf({
      'colony.group:project:Blog': { x: 40.5, y: 60 }, 'session-uuid-1': { x: 10, y: 10 },
      'colony.group:loose': { x: 'a', y: 1 }, 'colony.group:channels': { x: 120, y: -5 },
    })
    expect(read).toEqual({ 'colony.group:project:Blog': { x: 40.5, y: 60 }, 'colony.group:channels': { x: 100, y: 0 } })
  })

  it('keeps a place as a share of the canvas, so another size of it puts the group in the same part of it', () => {
    const at = toPercent({ x: 260, y: 150 }, 1040, 600)
    expect(at).toEqual({ x: 25, y: 25 })
    expect(fromPercent(at, 2080, 1200)).toEqual({ x: 520, y: 300 })
    expect(toPercent({ x: -40, y: 900 }, 1040, 600)).toEqual({ x: 0, y: 100 })
  })
})

describe('the line beside the title', () => {
  const t = (key: string, named?: Record<string, unknown>) => `${key.split('.').pop()}${named ? JSON.stringify(named) : ''}`

  it('names who waits first, then counts the rest', () => {
    expect(narrate({ waiting: ['Scout'], busy: 2, idle: 1, sleeping: 0, total: 4 }, t))
      .toBe('withRest{"lead":"waitingOne{\\"name\\":\\"Scout\\"}","rest":"busy{\\"count\\":2}sepidle{\\"count\\":1}"}')
    expect(narrate({ waiting: ['A', 'B', 'C'], busy: 0, idle: 0, sleeping: 0, total: 3 }, t))
      .toBe('waitingMany{"name":"A","count":2}')
  })

  it('says when there is nobody, only one, or all asleep', () => {
    expect(narrate({ waiting: [], busy: 0, idle: 0, sleeping: 0, total: 0 }, t)).toBe('none')
    expect(narrate({ waiting: [], busy: 1, idle: 0, sleeping: 0, total: 1, only: { name: 'Scout', doing: 'checking the rain' } }, t))
      .toBe('only{"name":"Scout","doing":"checking the rain"}')
    expect(narrate({ waiting: [], busy: 0, idle: 0, sleeping: 3, total: 3 }, t)).toBe('allAsleep{"count":3}')
  })
})

describe('the sizes', () => {
  it('lays the artwork out at 160 pixels', () => {
    expect(BASE_PX).toBe(MAX_PX)
    expect(hexCells(4).find(c => c.key === '0,0')).toEqual({ x: 0, y: 0, key: '0,0' })
  })
})
