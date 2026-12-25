/**
 * The colony's one frame loop (00-design-language.md 3.7): the pads following their members, the
 * familiars strolling and hopping, and what a drag does. Loaded after the first screen; until it
 * is there, the canvas shows the same layout standing still, and taking over shows the same
 * picture (no jump): the pads start on their target shape and sway in from nothing.
 *
 * The page renders the canvas (Vue); this only writes `transform` of the familiars and what hangs
 * on them, and the pads' `d`, every frame. It stops when the page is hidden, the canvas is off the
 * screen or gone, and, with reduced motion, as soon as nothing moves; it is woken by what moves
 * something. Every number of how it feels is in `feel.ts`.
 */
import { FEEL, type BodyKind } from './feel'
import { PAD_R, clamp, dist, keepInside, seeded, toPx, toWorld, type Layout, type Memory, type Mood, type Pt } from './arrange'
import { ANG, COS, PAD_N, SIN, integrate, padShape, padTarget, ringPath, topIn } from './pad'
import { gapBetween, gatherAt, sayWeights, snapShift } from './drag'
import { catTransform, hangTransform, padCircles, padRest, r1, tagTransform, turnedTransform } from './paint'

/** What the engine is told of each familiar. */
export interface CatFacts {
  kind: BodyKind
  mood: Mood
  /** Not to be picked up (one that is not there yet, or while what happened is replayed). */
  still: boolean
  /** May be dropped at the gate, to put its project away. */
  partable: boolean
  /** Whom it has to do with: lines are drawn to them while it is held. */
  related: string[]
}

/** One layout of the canvas, and what goes with it. */
export interface Scene {
  layout: Layout
  facts: Map<string, CatFacts>
  /** Where the open question's bubble stands, and the familiar it hangs on. */
  bubble: { id: string; x: number; y: number } | null
  /** Each group's tag, measured. */
  tags: Map<string, { w: number; h: number }>
}

export interface EngineHost {
  world: HTMLElement
  memory: Memory
  catEl(id: string): HTMLElement | null
  padEl(key: string): SVGPathElement | null
  tagEl(key: string): HTMLElement | null
  /** What hangs on a familiar and moves with it (its question mark, what it said). */
  hangers(id: string): HTMLElement[]
  bubbleEl(): HTMLElement | null
  tipEl(): HTMLElement | null
  linesEl(): SVGGElement | null
  /** The gate's mouth on the canvas: its middle, and how far it reaches across and up; null where there is no gate. */
  gateMouth(): Mouth | null
  /** Lay the colony out again from the memory (after a group was moved); calls `setScene`. */
  relayout(): void
  /** A familiar is held (or none is): it is drawn as held, leaning by so many degrees. */
  held(id: string | null, lean: number): void
  /** How near the gate the one held is: far, near, or in its mouth (let go now, it goes in); and by how much of its light it is met (0 to 1). */
  gateAt(how: GateNear, glow: number): void
  /** Who is on the way into the gate or out of it, and whether it is inside; null: nobody any more. */
  gateTook(id: string | null, inside: boolean): void
  /** Somebody went through the gate's mouth just now, in or out. */
  gateGulp(): void
  /** Whether anyone is in the gate, on the way into it or on the way out: it stays open. */
  gateBusy(on: boolean): void
  /** A familiar went into the gate: its project is to be put away (once the user says so). Until `giveBack`, it stays there. */
  parted(id: string): void
  /** The user moved a group (this one; others may have made room for it): where the groups stand now is to be kept. */
  moved(key: string): void
  /** One that left has walked off; it may be taken off the page. */
  gone(id: string): void
  /** A drag ended (put down, or called off): what was held back for the group in hand may follow now. */
  released?(): void
}

export type GateNear = 'far' | 'near' | 'in'
export interface Mouth { x: number; y: number; rx: number; ry: number }
/** On the way into the gate, inside it, or on the way out: from where, since when, and where the mouth is. */
interface Passage { phase: 'in' | 'inside' | 'out'; gulped?: boolean; asked?: boolean; t0: number; x: number; y: number; size: number; mouth: Mouth }
/** How large one is drawn inside the gate (share of its size): nearly nothing, and not nothing (it grows again from there). */
const INSIDE = 0.05

interface Tween { fx: number; fy: number; fz: number; tx: number; ty: number; tz: number; t0: number; dur: number; ease: ((p: number) => number) | null; hop?: boolean }
interface Carry { r: Float64Array; v: Float64Array; tgt: Float64Array; merging: boolean; closing: boolean }
interface Rec {
  id: string
  group: string
  el: HTMLElement | null
  wander: HTMLElement | null
  face: HTMLElement | null
  facts: CatFacts
  lk: number
  slot: Tween
  away: Tween | null
  wan: Tween | null
  hop: { t0: number; h: number; landed: boolean } | null
  drag: Pt | null
  /** In the gate's mouth, still in the hand: whether, and how far it is drawn in by now (0 to 1). */
  over: Mouth | null
  pull: number
  gate: Passage | null
  /** How much of its small pad is left on the way to the gate (0 to 1). */
  bare: number
  /** Leaves with its project, through the gate: where the mouth is. */
  into: Mouth | null
  /** Gathering, or walking back. `front`: back from the gate, and before it until it is home (the gate closes behind it). */
  body: { x: number; y: number; vx: number; vy: number; armed: boolean; done: boolean; front?: boolean } | null
  hold: boolean
  attached: boolean
  carry: Carry | null
  leaving: boolean
  gone: boolean
  sl: { x: number; y: number; z: number; done: boolean } | null
  pos: { x: number; y: number; size: number; lift: number } | null
  anc: Pt | null
  off: Pt
  rnd: () => number
  nextAt?: number
  walkDir: number
  faceDir: number
  room: number
  tf: string
  z: number
  walking: boolean
  lifted: boolean
  glance?: { dir: number; until: number }
}
interface PadRec {
  key: string
  path: SVGPathElement | null
  tag: HTMLElement | null
  shape: Float64Array
  cx: number
  cy: number
  s: number
  r: Float64Array
  v: Float64Array
  tgt: Float64Array
  fresh: boolean
  empty: boolean
  ask: boolean
  wob: { w1: number; w2: number; p1: number; p2: number; k: number }
  tagRel: Pt
  tagW: number
  restTop: number
  lastD: string
  tt: string
  leaving: boolean
}

/** Above all others, and above the gate (which stands among them, `ColonyCanvas.vue`): the one in the hand, and those that go through the gate. */
const HELD_Z = 9999

const range = (rnd: () => number, [a, b]: readonly [number, number]) => a + rnd() * (b - a)
const smooth = (p: number) => p * p * (3 - 2 * p)
const reduced = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true
const SPRING_C = 2 * FEEL.SPRING_ZETA * Math.sqrt(FEEL.SPRING_K)

function bezier(x1: number, y1: number, x2: number, y2: number) {
  const cx = 3 * x1, bx = 3 * (x2 - x1) - cx, ax = 1 - cx - bx
  const cy = 3 * y1, by = 3 * (y2 - y1) - cy, ay = 1 - cy - by
  const X = (t: number) => ((ax * t + bx) * t + cx) * t
  const Y = (t: number) => ((ay * t + by) * t + cy) * t
  return (p: number) => {
    if (p <= 0) return 0
    if (p >= 1) return 1
    let lo = 0, hi = 1, t = p
    for (let i = 0; i < 22; i += 1) {
      t = (lo + hi) / 2
      if (X(t) < p) lo = t; else hi = t
    }
    return Y(t)
  }
}
function tw(fx: number, fy: number, tx: number, ty: number, dur: number, now: number, fz = 0, tz = 0): Tween {
  return { fx, fy, fz, tx, ty, tz, t0: now, dur: Math.max(0, dur || 0), ease: null }
}

export class ColonyEngine {
  private host: EngineHost
  private scene: Scene | null = null
  private cats = new Map<string, Rec>()
  private ghosts = new Set<Rec>()
  private pads = new Map<string, PadRec>()
  private padsGone = new Set<PadRec>()
  private regroupAt = new Map<string, number>()
  private padDrag: { key: string; dx: number; dy: number } | null = null
  private firstDone = false
  private frozen = false
  /** Whether the groups may be moved (not before where the user left them was read from the host, or that read failed). */
  private editable = true
  private onScreen = true
  private raf = 0
  private last = 0
  private glanceAt = 0
  private movedAt = 0
  private look: Pt | null = null
  private lookT = 0
  private tipId: string | null = null
  private heldId: string | null = null
  /** The one let go in the gate's mouth, until it is given back or its project is gone. */
  private inGate: Rec | null = null
  /** Somebody goes into the gate, is in it or comes out: it takes nobody else meanwhile (anyone may be dragged elsewhere). */
  private gateWasBusy = false
  private lines = new Map<string, SVGLineElement>()
  private samples: number[] = []
  private tempo = { key: '', walk: 1400, ease: (p: number) => p }
  private watcher: IntersectionObserver | null = null
  private bubbleTf = ''
  private stopped = false
  /** Strolls and hops held back (measurements and frame strips only; the page never sets it). */
  private lifePaused = false
  /** Where each group last gathered, and each one's say in it (for measurements). */
  private settled: Record<string, { x: number; y: number; say: Record<string, number> }> = {}
  /** The last group let go: its gaps to the others then, and which one it moved up against (for measurements). */
  private lastSnap: { key: string; gaps: Record<string, number>; to: string | null } | null = null

  constructor(host: EngineHost) {
    this.host = host
    document.addEventListener('visibilitychange', this.onVisibility)
    host.world.addEventListener('pointermove', this.onPointerLook)
    host.world.addEventListener('pointerleave', this.onPointerLeave)
    if (typeof IntersectionObserver !== 'undefined') {
      this.watcher = new IntersectionObserver((entries) => {
        this.onScreen = entries.some(entry => entry.isIntersecting)
        if (this.onScreen) this.kick()
      })
      this.watcher.observe(host.world)
    }
  }

  destroy() {
    this.stopped = true
    this.halt()
    document.removeEventListener('visibilitychange', this.onVisibility)
    this.host.world.removeEventListener('pointermove', this.onPointerLook)
    this.host.world.removeEventListener('pointerleave', this.onPointerLeave)
    this.watcher?.disconnect()
    this.endDrags?.()
  }

  // ── What the page tells it ───────────────────────────────────
  /** A new layout: each familiar goes to its new place (walking), new ones walk in, gone ones walk off. */
  setScene(scene: Scene) {
    this.scene = scene
    this.readTempo()
    const L = scene.layout
    const now = performance.now()
    const walkMs = reduced() ? 0 : this.tempo.walk
    const seen = new Set<string>()
    for (const c of L.cats) {
      seen.add(c.id)
      const facts = scene.facts.get(c.id) ?? { kind: 'member', mood: 'idle', still: false, partable: false, related: [] }
      let rec = this.cats.get(c.id)
      if (!rec) {
        // Back while still walking off (the same element): that walk ends here, or both would place it.
        const back = [...this.ghosts].find(g => g.id === c.id)
        if (back) this.ghosts.delete(back)
        const el = this.host.catEl(c.id)
        rec = {
          id: c.id, group: c.group, el, wander: el?.querySelector<HTMLElement>('[data-wander]') ?? null, face: el?.querySelector<HTMLElement>('[data-face]') ?? null,
          facts, lk: 1, slot: tw(c.x, c.y, c.x, c.y, 0, now, c.size, c.size), away: null, wan: null, hop: null, drag: null, over: null, pull: 0, gate: null, bare: 1, into: null, body: null,
          hold: false, attached: true, carry: null, leaving: false, gone: false, sl: null, pos: null, anc: null, off: { x: 0, y: 0 },
          rnd: seeded(`${c.id}:life`), walkDir: 1, faceDir: 1, room: 0, tf: '', z: 0, walking: false, lifted: false,
        }
        this.cats.set(c.id, rec)
        // One back walks back from where it got to; new ones walk in from the nearest edge, joining the pad once near.
        if (back?.pos && walkMs) {
          rec.away = tw(back.pos.x - c.x, back.pos.y - c.y, 0, 0, walkMs, now)
          rec.attached = false
        } else if (this.firstDone && walkMs && !this.frozen) {
          const e = this.edgePoint(c, L.W, L.H)
          rec.away = tw(e.x - c.x, e.y - c.y, 0, 0, walkMs, now)
          rec.attached = false
        }
      } else if (rec.body) {
        // Gathering (or waiting to): the mass springs carry it; the new place is their target.
        rec.slot = tw(c.x, c.y, c.x, c.y, 0, now, c.size, c.size)
        rec.body.armed = true
        if (!walkMs && !rec.hold && !this.padHeld(c.group)) { rec.body = null; rec.attached = true; rec.carry = null }
      } else if (Math.abs(rec.slot.tx - c.x) > 0.5 || Math.abs(rec.slot.ty - c.y) > 0.5 || Math.abs(rec.slot.tz - c.size) > 0.5) {
        const cur = this.twAt(rec.slot, now)
        rec.slot = tw(cur.x, cur.y, c.x, c.y, walkMs, now, cur.z, c.size)
        if (rec.wan) { const w = this.twAt(rec.wan, now); rec.wan = tw(w.x, w.y, 0, 0, walkMs, now) }
      }
      if (rec.away && !rec.drag && !rec.leaving && (rec.away.tx || rec.away.ty)) {
        const a = this.twAt(rec.away, now)
        rec.away = tw(a.x, a.y, 0, 0, walkMs, now)
      }
      rec.el = this.host.catEl(c.id)
      rec.wander = rec.el?.querySelector<HTMLElement>('[data-wander]') ?? null
      rec.face = rec.el?.querySelector<HTMLElement>('[data-face]') ?? null
      rec.group = c.group
      rec.facts = facts
      rec.lk = c.lead && c.size > L.s ? c.size / L.s : 1
      if (rec.facts.still && rec.drag) this.cancelDrag?.()
    }
    // How far each may stroll: less the nearer another group's nearest one is, so pads never touch.
    for (const c of L.cats) {
      let dmin = Infinity
      for (const o of L.cats) if (o.group !== c.group) dmin = Math.min(dmin, Math.hypot(o.x - c.x, o.y - c.y))
      this.cats.get(c.id)!.room = clamp((dmin / L.s - 2 * PAD_R - FEEL.GAP_KEEP) / 2, 0, FEEL.WANDER_R)
    }
    for (const [id, rec] of this.cats) {
      if (seen.has(id)) continue
      this.cats.delete(id)
      this.dropBody(rec, now)
      rec.leaving = true
      rec.wan = null; rec.hop = null
      if (rec.drag) this.cancelDrag?.()
      // Gone while in the gate, or on the way in: nothing of it is left to walk off, or to come out.
      if (rec.gate && rec.gate.phase !== 'out') {
        if (rec.gate.phase === 'in') { this.host.held(null, 0); this.host.gateAt('far', 0) }
        this.host.gateTook(null, false)
        this.host.gone(id)
        continue
      }
      if (!walkMs || !rec.pos) { this.host.gone(id); continue }
      // Put away through the gate: those that belong to the one inside follow it. Any other walks off the canvas.
      const mouth = this.inGate?.group === rec.group ? this.host.gateMouth() : null
      if (mouth) { rec.into = mouth; if (rec.el) rec.el.style.opacity = '1' }
      const e = mouth ?? this.edgePoint(rec.pos, L.W, L.H)
      const cur = this.twAt(rec.slot, now)
      const a = rec.away ? this.twAt(rec.away, now) : { x: 0, y: 0 }
      rec.away = tw(a.x, a.y, e.x - cur.x, e.y - cur.y, walkMs, now)
      this.ghosts.add(rec)
    }
    if (this.inGate && !this.cats.has(this.inGate.id)) this.inGate = null
    this.tellGate()
    this.paintPads(scene)
    this.firstDone = true
    this.kick()
  }

  /** The groups in the user's hand: dragged by the pad or by one of their familiars, or waiting to gather after that. */
  inHand(): Set<string> {
    const keys = new Set(this.regroupAt.keys())
    if (this.padDrag) keys.add(this.padDrag.key)
    const held = this.heldId ? this.cats.get(this.heldId) : undefined
    if (held) keys.add(held.group)
    return keys
  }

  /** Moving the groups (drags, arrow keys) is allowed, or held back. Pressing a familiar still opens it. */
  setEditable(on: boolean) { this.editable = on }
  /** Whether a group can be moved now. */
  canEdit() { return this.editable && !this.frozen }

  /** While what happened is replayed: nobody strolls, and nobody is picked up. */
  setFrozen(frozen: boolean) {
    if (this.frozen === frozen) return
    this.frozen = frozen
    if (frozen) {
      this.cancelDrag?.()
      // One let go in the gate, and not asked about yet, is not asked about on what is replayed: it comes out again.
      if (this.inGate && !this.inGate.gate?.asked) this.giveBack()
      // One let go a moment ago does not gather on what is replayed (nor is a place kept from there): it walks back.
      this.callOffGathering()
      const now = performance.now()
      for (const rec of this.cats.values()) {
        if (!rec.wan) continue
        const w = this.twAt(rec.wan, now)
        rec.wan = tw(w.x, w.y, 0, 0, reduced() ? 0 : this.tempo.walk * 0.6, now)
      }
    }
    this.kick()
  }

  /** The user tidied up: nothing let go a moment ago gathers any more; those waiting walk to their new places. */
  forgetMoves() {
    this.callOffGathering()
    this.settled = {}
    this.kick()
  }
  /** Nothing let go a moment ago gathers any more: those waiting walk to their places. */
  private callOffGathering() {
    this.regroupAt.clear()
    for (const r of this.cats.values()) {
      if (!r.hold) continue
      r.hold = false
      if (r.body) r.body.armed = true
    }
  }

  /** What went into the gate is not put away after all: it comes out again and walks back to its place. */
  giveBack() {
    const rec = this.inGate
    this.inGate = null
    if (!rec?.gate) return
    if (rec.gate.phase === 'in') { this.host.held(null, 0); this.host.gateAt('far', 0) }
    rec.gate = { ...rec.gate, phase: 'out', t0: performance.now(), mouth: this.host.gateMouth() ?? rec.gate.mouth }
    this.host.gateTook(rec.id, false)
    this.host.gateGulp()
    this.kick()
  }
  private tellGate() {
    let busy = false
    for (const rec of this.cats.values()) if (rec.gate) busy = true
    for (const rec of this.ghosts) if (rec.into) busy = true
    if (busy === this.gateWasBusy) return
    this.gateWasBusy = busy
    this.host.gateBusy(busy)
  }

  /** Hold strolls and hops back, for measuring a drag alone (the page does not use it). */
  pauseLife(paused: boolean) {
    this.lifePaused = paused
    this.kick()
  }

  /** Whether the click that came is the end of a drag (and opens nothing). */
  justDragged() { return performance.now() - this.movedAt < 120 }

  /** The pointer is over a familiar (its tip shows); null: over none. */
  setTip(id: string | null) {
    this.tipId = id
    this.follow()
  }

  /** Every frame's time in the loop, in milliseconds (`reset` starts counting anew). */
  perf(reset = false) {
    if (reset) { this.samples.length = 0; return null }
    const a = this.samples
    if (!a.length) return { n: 0, avg: 0, p95: 0, max: 0 }
    const sorted = a.slice().sort((x, y) => x - y)
    return { n: a.length, avg: a.reduce((x, y) => x + y, 0) / a.length, p95: sorted[Math.floor(a.length * 0.95)]!, max: sorted[a.length - 1]! }
  }
  /** The narrowest gap between two groups as laid out now, in bodies, counting their tags (for measurements). */
  gapOf(a: string, b: string) {
    const L = this.scene?.layout
    const ca = L?.clusters.find(c => c.key === a), cb = L?.clusters.find(c => c.key === b)
    return ca && cb ? gapBetween(ca, cb).gap : null
  }
  /** Whether a frame is asked for. */
  get running() { return this.raf !== 0 }
  /** Where each familiar is now, for tests and measurements. */
  debug() {
    const cats = [...this.cats.values()].filter(r => r.pos).map(r => ({
      id: r.id, group: r.group, x: r.pos!.x, y: r.pos!.y, size: r.pos!.size, ax: r.anc?.x ?? r.pos!.x, ay: r.anc?.y ?? r.pos!.y,
      kind: r.facts.kind, held: !!r.drag, hold: r.hold, body: !!r.body, attached: r.attached, carry: !!r.carry, hop: !!r.hop, walking: r.walking,
    }))
    const pads: Record<string, { cx: number; cy: number }> = {}
    this.pads.forEach((p, key) => { pads[key] = { cx: p.cx, cy: p.cy } })
    const L = this.scene?.layout
    return {
      cats, pads, running: this.running, manual: !!this.host.memory.manual, pending: [...this.regroupAt.keys()], frozen: this.frozen,
      s: L?.s ?? 0, W: L?.W ?? 0, H: L?.H ?? 0, settled: JSON.parse(JSON.stringify(this.settled)) as typeof this.settled, lastSnap: this.lastSnap,
      // Where each group is laid out to stand (bodies), as the layout has it now.
      pos: JSON.parse(JSON.stringify(this.host.memory.pos)) as Record<string, { x: number; y: number }>,
      // Where each familiar is to stand (pixels of the canvas), as the layout has it now: they walk there.
      targets: Object.fromEntries((L?.cats ?? []).map(c => [c.id, { x: c.x, y: c.y }])) as Record<string, { x: number; y: number }>,
      // The middle of each group (pixels of the canvas), as its place is kept by the host.
      middles: Object.fromEntries((L?.clusters ?? []).map(c => [c.key, toPx(L!, { x: c.o.x + c.cen.x, y: c.o.y + c.cen.y })])) as Record<string, { x: number; y: number }>,
    }
  }

  // ── The loop ─────────────────────────────────────────────────
  kick = () => {
    if (this.raf || this.stopped || !this.scene || !this.host.world.isConnected || document.hidden || !this.onScreen) return
    this.raf = requestAnimationFrame(this.frame)
  }
  private halt() {
    if (this.raf) cancelAnimationFrame(this.raf)
    this.raf = 0
    this.last = 0
  }
  private onVisibility = () => { if (!document.hidden) this.kick() }
  private frame = (now: number) => {
    this.raf = 0
    if (this.stopped || !this.scene || !this.host.world.isConnected || document.hidden || !this.onScreen) { this.halt(); return }
    const t0 = performance.now()
    // Long since the last frame (the page was hidden): everyone's next move moves on by as much,
    // so they do not all go at once when it is back.
    if (this.last && now - this.last > 400) {
      const gap = now - this.last
      for (const rec of this.cats.values()) if (rec.nextAt !== undefined) rec.nextAt += gap
      this.last = now - 1000 / 60
    }
    const dt = this.last ? Math.min((now - this.last) / 1000, 1 / 20) : 1 / 60
    this.last = now
    const alive = this.step(now, dt)
    this.samples.push(performance.now() - t0)
    if (this.samples.length > 3000) this.samples.splice(0, 1000)
    // A step may have asked for a frame already (a group gathered and the colony was laid out anew): never a second.
    if (alive) { if (!this.raf) this.raf = requestAnimationFrame(this.frame) } else if (!this.raf) this.last = 0
  }
  private live() { return !reduced() && !this.frozen }

  private groupsNow = new Map<string, Rec[]>()
  private step(now: number, dt: number) {
    const live = this.live()
    let alive = live
    if (live && !this.lifePaused) this.life(now)
    this.groupsNow.forEach(list => { list.length = 0 })
    const join = (rec: Rec) => {
      let g = this.groupsNow.get(rec.group)
      if (!g) { g = []; this.groupsNow.set(rec.group, g) }
      g.push(rec)
    }
    if (this.regroupAt.size) {
      alive = true
      for (const [key, at] of [...this.regroupAt]) {
        if (now < at || this.handling(key)) continue
        this.regroupAt.delete(key)
        this.regroup(key)
      }
    }
    for (const rec of this.cats.values()) { if (this.catStep(rec, now, dt)) alive = true; join(rec) }
    for (const rec of [...this.ghosts]) {
      alive = true
      this.catStep(rec, now, dt)
      if (rec.gone) {
        this.ghosts.delete(rec)
        if (rec.into) this.host.gateGulp()
        this.host.gone(rec.id)
      } else join(rec)
    }
    this.tellGate()
    this.groupsNow.forEach(list => this.rejoin(list))
    for (const pad of this.pads.values()) if (this.padStep(pad, this.groupsNow.get(pad.key) ?? [], now, dt, live)) alive = true
    for (const pad of [...this.padsGone]) {
      if (!pad.path?.isConnected) { this.padsGone.delete(pad); continue }
      this.padStep(pad, [], now, dt, live)
      alive = true
    }
    this.follow()
    return alive
  }

  // ── Living together ──────────────────────────────────────────
  private moving(rec: Rec, now: number) { return !!rec.hop || !!(rec.wan && now < rec.wan.t0 + rec.wan.dur) }
  /** Idle or busy, on its pad, not walking off, held, gathering, walking back or at something else. */
  private canAct(rec: Rec, now: number) {
    const m = rec.facts.mood
    return (m === 'idle' || m === 'busy') && !rec.facts.still && rec.attached && !rec.away && !rec.body && !rec.drag && !rec.gate && !rec.leaving && !this.moving(rec, now)
  }
  private life(now: number) {
    let active = 0
    for (const rec of this.cats.values()) if (this.moving(rec, now)) active += 1
    for (const rec of this.cats.values()) {
      if (!rec.pos) continue
      const idle = rec.facts.mood === 'idle'
      if (rec.nextAt === undefined) {
        rec.nextAt = now + 1000 * (idle ? range(rec.rnd, [1.5, FEEL.WANDER_EVERY[1]]) : range(rec.rnd, [4, FEEL.BUSY_HOP_EVERY[1]]))
        continue
      }
      if (now < rec.nextAt) continue
      if (!this.canAct(rec, now)) { rec.nextAt = now + 1500 + rec.rnd() * 2500; continue }
      if (active >= FEEL.MAX_ACTIVE) { rec.nextAt = now + 700 + rec.rnd() * 2300; continue }
      const ok = idle ? (rec.rnd() < FEEL.IDLE_HOP ? this.hop(rec, now, rec.rnd() < 0.5) : this.wander(rec, now)) : this.hop(rec, now, false)
      if (ok) active += 1
    }
    if (now >= this.glanceAt) { this.glanceAt = now + 1700; this.glance(now) }
  }
  private canTurn(rec: Rec) { return (rec.facts.mood === 'idle' || rec.facts.mood === 'busy') && !rec.drag }
  private baseFacing(rec: Rec, now: number) {
    const p = rec.pos
    if (!p || !this.canTurn(rec)) return 1
    if (this.look && Math.hypot(this.look.x - p.x, this.look.y - p.y) < p.size * 2.4) return this.look.x < p.x ? -1 : 1
    if (rec.glance && rec.glance.until > now) return rec.glance.dir
    const pad = this.pads.get(rec.group)
    if (!pad || Math.abs(pad.cx - p.x) < 4) return 1
    return pad.cx < p.x ? -1 : 1
  }
  private onPointerLook = (e: PointerEvent) => {
    const now = performance.now()
    if (now - this.lookT < 120 || reduced()) return
    this.lookT = now
    const r = this.host.world.getBoundingClientRect()
    this.look = { x: e.clientX - r.left, y: e.clientY - r.top }
    this.kick()
  }
  private onPointerLeave = () => { this.look = null; this.kick() }
  private glance(now: number) {
    const awake = [...this.cats.values()].filter(r => r.pos && this.canTurn(r) && !r.leaving)
    if (awake.length < 2 || Math.random() >= 0.6) return
    const a = awake[Math.floor(Math.random() * awake.length)]!
    const others = awake.filter(r => r !== a && r.group === a.group)
    if (!others.length) return
    const near = (r: Rec) => Math.hypot(r.pos!.x - a.pos!.x, r.pos!.y - a.pos!.y)
    const b = others.reduce((x, y) => (near(y) < near(x) ? y : x))
    a.glance = { dir: b.pos!.x < a.pos!.x ? -1 : 1, until: now + 2400 + Math.random() * 1500 }
    if (Math.random() < 0.5) b.glance = { dir: a.pos!.x < b.pos!.x ? -1 : 1, until: now + 2000 }
  }
  /** Whether it may stand at this offset: on no other familiar (nor where one is going), not under the bubble, inside the canvas. */
  private clearFor(rec: Rec, ox: number, oy: number) {
    const L = this.scene!.layout
    const size = rec.pos!.size
    const px = rec.sl!.x + ox, py = rec.sl!.y + oy
    const mx = (px + rec.pos!.x) / 2, my = (py + rec.pos!.y) / 2
    if (px < size * 0.45 || px > L.W - size * 0.45 || py < size * 0.66 || py > L.H - size * 0.4) return false
    for (const o of this.cats.values()) {
      if (o === rec || !o.pos || o.leaving || o.drag) continue
      const m = Math.min(size, o.pos.size)
      const spots = [o.pos.x, o.pos.y]
      if (o.wan && o.sl) spots.push(o.sl.x + o.wan.tx, o.sl.y + o.wan.ty)
      for (let k = 0; k < spots.length; k += 2) {
        const qx = spots[k]!, qy = spots[k + 1]!
        if (Math.abs(px - qx) < m * 0.8 && Math.abs(py - qy) < m * 0.62) return false
        if (Math.abs(mx - qx) < m * 0.8 && Math.abs(my - qy) < m * 0.62) return false
      }
    }
    const B = this.bubbleBox()
    if (B && px + size * 0.44 > B.x - 8 && px - size * 0.44 < B.x + B.w + 8 && py + size * 0.4 > B.y - 8 && py - size * 0.68 < B.y + B.h + 8) return false
    return true
  }
  private bubbleBox() {
    const el = this.host.bubbleEl()
    const at = this.scene?.bubble
    if (!el || !at) return null
    return { x: at.x, y: at.y, w: el.offsetWidth, h: el.offsetHeight }
  }
  private wander(rec: Rec, now: number) {
    const size = rec.pos!.size, cur = rec.off
    let tx = 0, ty = 0, found = false
    if ((Math.abs(cur.x) > 1 || Math.abs(cur.y) > 1) && rec.rnd() < FEEL.WANDER_HOME) found = true
    else {
      for (let k = 0; k < 8 && !found; k += 1) {
        const a = rec.rnd() * Math.PI * 2
        const rad = (0.35 + 0.65 * Math.sqrt(rec.rnd())) * rec.room * size
        tx = Math.cos(a) * rad; ty = Math.sin(a) * rad * 0.55
        if (Math.hypot(tx - cur.x, ty - cur.y) < 0.08 * size) continue
        found = this.clearFor(rec, tx, ty)
      }
      if (!found && (Math.abs(cur.x) > 1 || Math.abs(cur.y) > 1)) { tx = 0; ty = 0; found = true }
    }
    if (!found) { rec.nextAt = now + 2000 + rec.rnd() * 3000; return false }
    const dur = clamp(Math.hypot(tx - cur.x, ty - cur.y) / size / FEEL.WANDER_SPEED, 0.6, 2.4) * 1000
    rec.wan = tw(cur.x, cur.y, tx, ty, dur, now)
    rec.walkDir = tx < cur.x ? -1 : 1
    rec.nextAt = now + dur + 1000 * range(rec.rnd, !tx && !ty ? FEEL.WANDER_EVERY : FEEL.WANDER_STAY)
    return true
  }
  private hop(rec: Rec, now: number, side: boolean) {
    const size = rec.pos!.size, cur = rec.off
    const [A, B, C] = FEEL.HOP_MS
    if (side) {
      for (let k = 0; k < 6; k += 1) {
        const a = rec.rnd() * Math.PI * 2
        const st = FEEL.HOP_STEP * (0.6 + 0.4 * rec.rnd()) * size
        const tx = cur.x + Math.cos(a) * st, ty = cur.y + Math.sin(a) * st * 0.5
        if (Math.hypot(tx, ty / 0.55) > rec.room * size || !this.clearFor(rec, tx, ty)) continue
        rec.wan = Object.assign(tw(cur.x, cur.y, tx, ty, B, now + A), { hop: true, ease: smooth })
        rec.walkDir = tx < cur.x ? -1 : 1
        break
      }
    }
    rec.hop = { t0: now, h: FEEL.HOP_H * size, landed: false }
    rec.nextAt = now + A + B + C + 1000 * range(rec.rnd, rec.facts.mood === 'idle' ? FEEL.WANDER_EVERY : FEEL.BUSY_HOP_EVERY)
    return true
  }
  /** Landing: the pad bulges out where it lands (a push to those springs) and settles. */
  private bulge(rec: Rec) {
    const pad = this.pads.get(rec.group)
    if (!pad || !rec.attached || reduced() || !rec.pos) return
    const b = rec.pos.size / rec.lk
    const dx = rec.pos.x - pad.cx, dy = rec.pos.y + b * 0.08 - pad.cy, d = Math.hypot(dx, dy)
    const kick0 = FEEL.HOP_BULGE * b * Math.sqrt(FEEL.SPRING_K) * 1.9
    for (let i = 0; i < PAD_N; i += 1) {
      let f = 1
      if (d > 0.25 * b) {
        const c = (COS[i]! * dx + SIN[i]! * dy) / d
        f = c > 0.55 ? ((c - 0.55) / 0.45) ** 1.5 : 0
      }
      pad.v[i] = pad.v[i]! + kick0 * f
    }
  }
  /** Torn away: a small pad of its own under it, a neck towards the old one at first, then round. */
  private makeCarry(rec: Rec, ax: number, ay: number) {
    const b = rec.pos!.size / rec.lk
    const d = Math.hypot(ax, ay) || 1
    const nx = -ax / d, ny = -ay / d
    const r = new Float64Array(PAD_N)
    padTarget([0, 0, FEEL.CARRY_R * b, nx * 0.62 * b, ny * 0.62 * b, 0.26 * b], FEEL.CARRY_R * b * 0.8, null, r)
    rec.carry = { r, v: new Float64Array(PAD_N), tgt: new Float64Array(PAD_N), merging: false, closing: false }
  }

  // ── Each familiar, each frame ────────────────────────────────
  private catStep(rec: Rec, now: number, dt: number) {
    let alive = false, walking = false
    const sl = this.twAt(rec.slot, now)
    rec.sl = sl
    if (!sl.done) alive = true
    const size = sl.z
    let ax = 0, ay = 0
    let shown = size, turn = 0
    if (rec.drag) { ax = rec.drag.x - sl.x; ay = rec.drag.y - sl.y; alive = true }
    else if (rec.gate) {
      const g = this.passStep(rec, now, size)
      ax = g.x - sl.x; ay = g.y - sl.y; shown = g.size; turn = g.turn
      if (g.moving) alive = true
    } else if (rec.body) {
      const b = rec.body
      this.bodyStep(rec, sl, dt)
      ax = b.x - sl.x; ay = b.y - sl.y; alive = true
      const speed = Math.hypot(b.vx, b.vy)
      if (speed > 0.25 * size) { walking = true; if (Math.abs(b.vx) > 0.1 * size) rec.walkDir = b.vx < 0 ? -1 : 1 }
      if (b.done) {
        // Home again from the gate: it lands, and its pad gives a little.
        if (b.front) { this.release(rec); this.bulge(rec) }
        rec.body = null
      }
    } else if (rec.away) {
      const a = this.twAt(rec.away, now)
      ax = a.x; ay = a.y
      // Into the gate: smaller over the last third of the way.
      if (rec.into) shown = size * (1 - (1 - INSIDE) * clamp(((now - rec.away.t0) / rec.away.dur - 0.62) / 0.38, 0, 1) ** 2)
      if (!a.done) { alive = true; walking = true; rec.walkDir = rec.away.tx < rec.away.fx ? -1 : 1 }
      else if (rec.leaving) rec.gone = true
      else if (!rec.away.tx && !rec.away.ty) rec.away = null
    }
    let wx = 0, wy = 0
    if (rec.wan) {
      const w = this.twAt(rec.wan, now)
      wx = w.x; wy = w.y
      if (!w.done) { alive = true; if (!rec.wan.hop && now >= rec.wan.t0) walking = true }
      else if (!rec.wan.tx && !rec.wan.ty) rec.wan = null
    }
    rec.off = { x: wx, y: wy }
    let lift = 0, sx = 1, sy = 1
    if (rec.hop) {
      alive = true
      const [A, B, C] = FEEL.HOP_MS
      const e = now - rec.hop.t0
      if (e < A) { const k = Math.sin((e / A) * Math.PI / 2); sy = 1 - 0.12 * k; sx = 1 + 0.07 * k }
      else if (e < A + B) { const p = (e - A) / B, q = (1 - 2 * p) ** 2; lift = rec.hop.h * 4 * p * (1 - p); sy = 1 + 0.09 * q; sx = 1 - 0.05 * q }
      else if (e < A + B + C) {
        if (!rec.hop.landed) { rec.hop.landed = true; if (rec.pos) this.bulge(rec) }
        const p = (e - A - B) / C, w = Math.exp(-4 * p) * Math.cos(2.2 * Math.PI * p)
        sy = 1 - 0.12 * w; sx = 1 + 0.07 * w
      } else rec.hop = null
    }
    let x = sl.x + ax + wx, y = sl.y + ay + wy
    if (rec.over || rec.pull) {
      // In the gate's mouth, still in the hand: drawn a little further in, and smaller. It eases back once out of it.
      const goal = rec.over ? 1 : 0
      rec.pull = reduced() ? goal : rec.pull + (goal - rec.pull) * (1 - Math.exp(-FEEL.GATE_EASE * dt))
      if (Math.abs(goal - rec.pull) < 0.01) rec.pull = goal; else alive = true
      if (rec.over) { x += (rec.over.x - x) * FEEL.GATE_PULL * rec.pull; y += (rec.over.y - y) * FEEL.GATE_PULL * rec.pull }
      shown *= 1 - (1 - FEEL.GATE_SHRINK) * rec.pull
    }
    rec.pos = { x, y, size: shown, lift }
    rec.anc = { x: sl.x + ax, y: sl.y + ay }
    // On its pad or torn away: dragged further than BREAK tears it off; walking in or back within REJOIN joins it again.
    const d = Math.hypot(ax, ay) / size
    if (rec.body || rec.gate) { /* rejoin() decides, once it walks back; on no pad while in the gate */ } else if (rec.attached && d > FEEL.BREAK) { rec.attached = false; if (rec.drag) this.makeCarry(rec, ax, ay) }
    else if (!rec.attached && !rec.leaving && d < FEEL.REJOIN) { rec.attached = true; if (rec.carry) rec.carry.merging = true }
    const el = rec.el
    if (!el) return alive
    const tf = turn ? turnedTransform(x, y, shown, turn) : catTransform(x, y, shown)
    if (tf !== rec.tf) { el.style.transform = tf; rec.tf = tf }
    if ((rec.hop || rec.lifted) && rec.wander) {
      const lb = (lift * 160) / size
      rec.wander.style.transform = rec.hop ? `translate(0px, ${-r1(lb)}px) scale(${sx.toFixed(3)}, ${sy.toFixed(3)})` : ''
      el.style.setProperty('--cc-lift', `${r1(lb / 0.625)}px`)
      el.style.setProperty('--cc-shade', (1 - (0.35 * lift) / (FEEL.HOP_H * size)).toFixed(3))
      rec.lifted = !!rec.hop
    }
    if (walking !== rec.walking) { el.classList.toggle('is-walking', walking); rec.walking = walking }
    const z = rec.drag || rec.gate || rec.into || rec.body?.front ? HELD_Z : Math.round(y)
    if (z !== rec.z) { el.style.zIndex = String(z); rec.z = z }
    const sideHop = rec.hop && rec.wan && rec.wan.hop
    const face = rec.drag || rec.gate?.phase === 'in' ? 1 : (walking || rec.gate || sideHop) ? rec.walkDir : this.baseFacing(rec, now)
    if (face !== rec.faceDir) { rec.face?.classList.toggle('is-left', face < 0); rec.faceDir = face }
    return alive
  }

  /** One step of going into the gate or coming out of it. Inside, it stands still in the middle of the mouth. */
  private passStep(rec: Rec, now: number, size: number): { x: number; y: number; size: number; turn: number; moving: boolean } {
    const g = rec.gate!
    const least = size * INSIDE
    if (g.phase === 'inside') {
      if (!g.asked && (reduced() || now - g.t0 >= FEEL.GATE_IN_MS + FEEL.GATE_ASK_MS)) { g.asked = true; this.host.parted(rec.id) }
      return { x: g.mouth.x, y: g.mouth.y, size: least, turn: 0, moving: !g.asked }
    }
    // The page may be scrolled meanwhile, and the gate goes along.
    g.mouth = this.host.gateMouth() ?? g.mouth
    const M = g.mouth
    const p = reduced() ? 1 : clamp((now - g.t0) / (g.phase === 'in' ? FEEL.GATE_IN_MS : FEEL.GATE_OUT_MS), 0, 1)
    if (g.phase === 'in') {
      if (p >= 1) {
        g.phase = 'inside'
        // It turns towards its place while it is not seen: on the way out that would hide it for a moment.
        rec.walkDir = rec.slot.tx < M.x ? -1 : 1
        this.host.gateTook(rec.id, true)
        this.host.held(null, 0)
        this.host.gateAt('far', 0)
        return { x: M.x, y: M.y, size: least, turn: 0, moving: true }
      }
      // A little before it is gone, so that the gate gulps as it goes.
      if (p > 0.66 && !g.gulped) { g.gulped = true; this.host.gateGulp() }
      // To the middle at once, smaller and turning ever faster.
      const near = 1 - (1 - p) ** 3, deep = p ** 2.4
      return { x: g.x + (M.x - g.x) * near, y: g.y + (M.y - g.y) * near, size: g.size + (least - g.size) * deep, turn: FEEL.GATE_SPIN * deep, moving: true }
    }
    if (p >= 1) {
      // Out: from here it walks back the way one does that was dragged away.
      rec.gate = null
      this.host.gateTook(null, false)
      rec.body = { x: M.x, y: M.y, vx: 0, vy: 0, armed: true, done: false, front: true }
      this.release(rec)
      return { x: M.x, y: M.y, size, turn: 0, moving: true }
    }
    const back = (1 - p) ** 2.4
    return { x: M.x, y: M.y, size: size + (least - size) * back, turn: -FEEL.GATE_SPIN * back, moving: true }
  }
  /** Let go: its body settles (the figure's own motion). */
  private release(rec: Rec) {
    rec.el?.classList.add('is-released')
    setTimeout(() => rec.el?.classList.remove('is-released'), 500)
  }

  // ── Pads ─────────────────────────────────────────────────────
  private paintPads(scene: Scene) {
    const L = scene.layout
    const seen = new Set<string>()
    for (const g of L.groups) {
      seen.add(g.key)
      let pad = this.pads.get(g.key)
      const { cx, cy, base } = padRest(g.cats, L.s)
      if (!pad) {
        // Its group back while it was still shrinking away (the same path): it grows again from how it is, or both would draw it.
        pad = [...this.padsGone].find(gone => gone.key === g.key)
        if (pad) {
          this.padsGone.delete(pad)
          pad.leaving = false
          pad.lastD = ''; pad.tt = ''
          this.pads.set(g.key, pad)
        }
      }
      if (!pad) {
        const rnd = seeded(`${g.key}:wobble`)
        const T = range(rnd, FEEL.WOBBLE_T)
        pad = {
          key: g.key, path: null, tag: null, shape: padShape(g.key), cx, cy, s: base,
          r: new Float64Array(PAD_N).fill(2), v: new Float64Array(PAD_N), tgt: new Float64Array(PAD_N),
          fresh: true, empty: false, ask: false, wob: { w1: (Math.PI * 2) / T, w2: (Math.PI * 2) / (T * 1.37), p1: rnd() * 6.28, p2: rnd() * 6.28, k: 0 },
          tagRel: { x: 0, y: 0 }, tagW: 80, restTop: 0, lastD: '', tt: '', leaving: false,
        }
        // One that comes later grows from a point.
        if (this.firstDone && !reduced()) { pad.fresh = false; pad.r.fill(1) }
        this.pads.set(g.key, pad)
      }
      pad.path = this.host.padEl(g.key)
      pad.tag = this.host.tagEl(g.key)
      pad.ask = g.rank === 0
      pad.tagRel = { x: g.tagAt.x - cx, y: g.tagAt.y - cy }
      pad.tagW = scene.tags.get(g.key)?.w ?? 80
      const out = new Float64Array(PAD_N)
      padTarget(padCircles(g.cats, L.s, cx, cy), base * PAD_R * 0.9, pad.shape, out)
      const xs = new Float64Array(PAD_N), ys = new Float64Array(PAD_N)
      for (let i = 0; i < PAD_N; i += 1) { xs[i] = cx + COS[i]! * out[i]!; ys[i] = cy + SIN[i]! * out[i]! }
      pad.restTop = topIn(xs, ys, cx, cy, pad.tagRel.x, pad.tagW)
      if (pad.fresh) { pad.cx = cx; pad.cy = cy; pad.s = base }
    }
    for (const [key, pad] of this.pads) {
      if (seen.has(key)) continue
      this.pads.delete(key)
      pad.leaving = true
      if (!reduced()) this.padsGone.add(pad)
    }
  }

  private PX = new Float64Array(PAD_N)
  private PY = new Float64Array(PAD_N)
  private CIRC: number[] = []
  private padStep(pad: PadRec, list: Rec[], now: number, dt: number, live: boolean) {
    // The middle follows those on the pad where they are (not counting strolls and hops); those
    // held or waiting to gather count only where they belong (the pad stretches towards them).
    let n = 0, ss = 0, chasing = false
    const main = { n: 0, x: 0, y: 0 }, held = { n: 0, x: 0, y: 0 }
    for (const rec of list) {
      if (rec.leaving || !rec.sl) continue
      ss += rec.sl.z / rec.lk; n += 1
      if (!rec.attached || !rec.anc) continue
      const g = rec.drag || rec.hold ? held : main
      const at = g === held ? rec.sl : rec.anc
      g.x += at.x; g.y += at.y; g.n += 1
    }
    if (n && !pad.leaving) {
      pad.s = ss / n
      const g = main.n ? main : held.n ? held : null
      if (g) {
        const tx = g.x / g.n, ty = g.y / g.n + pad.s * 0.08
        if (pad.fresh || pad.empty || reduced()) { pad.cx = tx; pad.cy = ty }
        else {
          const k = 1 - Math.exp(-FEEL.PAD_FOLLOW * dt)
          pad.cx += (tx - pad.cx) * k; pad.cy += (ty - pad.cy) * k
          if (Math.abs(tx - pad.cx) + Math.abs(ty - pad.cy) > 0.3) chasing = true; else { pad.cx = tx; pad.cy = ty }
        }
        pad.empty = false
      } else pad.empty = true
    }
    const cx = pad.cx, cy = pad.cy, s = pad.s
    const CIRC = this.CIRC
    CIRC.length = 0
    if (!pad.leaving) {
      for (const rec of list) {
        if (!rec.attached || !rec.pos) continue
        const b = rec.pos.size / rec.lk
        CIRC.push(rec.pos.x - cx, rec.pos.y + b * 0.08 - cy, PAD_R * b * (rec.lk > 1 ? 1.05 : 1))
      }
    }
    padTarget(CIRC, pad.leaving ? 1 : s * PAD_R * 0.9, pad.shape, pad.tgt)
    let alive = integrate(pad.r, pad.v, pad.tgt, dt, pad.fresh || reduced(), FEEL.SPRING_K, SPRING_C) || chasing
    pad.fresh = false
    const wob = pad.wob
    const goal = live ? (pad.ask ? FEEL.WOBBLE_ASK_A : FEEL.WOBBLE_A) : 0
    if (reduced()) wob.k = 0
    else if (Math.abs(goal - wob.k) > 2e-4) { wob.k += (goal - wob.k) * Math.min(1, dt * 2); alive = true } else wob.k = goal
    const t = now / 1000, ph1 = wob.w1 * t + wob.p1, ph2 = wob.w2 * t + wob.p2
    const PX = this.PX, PY = this.PY
    for (let i = 0; i < PAD_N; i += 1) {
      const k = wob.k ? 1 + wob.k * (0.62 * Math.sin(2 * ANG[i]! + ph1) + 0.38 * Math.sin(3 * ANG[i]! - ph2)) : 1
      const R = pad.r[i]! * k
      PX[i] = cx + COS[i]! * R; PY[i] = cy + SIN[i]! * R
    }
    let d = ringPath(PX, PY)
    if (pad.tag && !pad.leaving) {
      const top = topIn(PX, PY, cx, cy, pad.tagRel.x, pad.tagW)
      const lift = clamp(top - pad.restTop, -0.25 * s, 0.15 * s)
      const tt = tagTransform(cx + pad.tagRel.x, cy + pad.tagRel.y + lift, pad.tagW, this.scene?.layout.W)
      if (tt !== pad.tt) { pad.tag.style.transform = tt; pad.tt = tt }
    }
    for (const rec of list) {
      const cr = rec.carry
      if (!cr || !rec.pos) continue
      const b = rec.pos.size / rec.lk, ccx = rec.pos.x, ccy = rec.pos.y + b * 0.08
      if (cr.merging && !cr.closing) {
        // Once the big pad reaches under it, the small one goes: no ground shows in between.
        const dx = ccx - cx, dy = ccy - cy, dd = Math.hypot(dx, dy)
        const i = Math.round((((Math.atan2(dy, dx) + Math.PI * 2) % (Math.PI * 2)) / (Math.PI * 2)) * PAD_N) % PAD_N
        if (dd < 0.3 * b || pad.r[i]! >= dd + 0.1 * b) cr.closing = true
      }
      cr.tgt.fill(cr.closing ? 1 : Math.max(1, FEEL.CARRY_R * b * rec.bare))
      const still = !integrate(cr.r, cr.v, cr.tgt, dt, reduced(), FEEL.SPRING_K, SPRING_C)
      if (cr.closing && still) { rec.carry = null; continue }
      alive = true
      for (let i = 0; i < PAD_N; i += 1) { PX[i] = ccx + COS[i]! * cr.r[i]!; PY[i] = ccy + SIN[i]! * cr.r[i]! }
      d += ringPath(PX, PY)
    }
    if (d !== pad.lastD && pad.path) { pad.path.setAttribute('d', d); pad.lastD = d }
    return alive
  }

  /** What hangs on the familiars follows them: the question marks, what they said, the bubble, the tip, the lines. */
  private follow() {
    for (const rec of this.cats.values()) {
      if (!rec.pos) continue
      const hangers = this.host.hangers(rec.id)
      if (!hangers.length) continue
      const p = rec.pos
      for (const el of hangers) {
        const tf = hangTransform(el.dataset.hang, p)
        if (el.style.transform !== tf) el.style.transform = tf
      }
    }
    const B = this.scene?.bubble
    const bub = this.host.bubbleEl()
    if (B && bub) {
      const rec = this.cats.get(B.id)
      const home = this.scene!.layout.cats.find(c => c.id === B.id)
      if (rec?.pos && home) {
        const tf = `translate(${r1(B.x + rec.pos.x - home.x)}px, ${r1(B.y + rec.pos.y - home.y)}px)`
        if (tf !== this.bubbleTf || bub.style.transform !== tf) { bub.style.transform = tf; this.bubbleTf = tf }
      }
    }
    const tip = this.host.tipEl()
    const trec = this.tipId ? this.cats.get(this.tipId) : undefined
    if (tip && trec?.pos) tip.style.transform = `translate(${r1(trec.pos.x)}px, ${r1(trec.pos.y + trec.pos.size * 0.42)}px) translate(-50%, 0)`
    this.drawLines()
  }
  private drawLines() {
    const g = this.host.linesEl()
    if (!g) return
    const from = this.heldId ? this.cats.get(this.heldId) : undefined
    const to = from?.pos ? from.facts.related.map(id => this.cats.get(id)).filter((r): r is Rec => !!r?.pos) : []
    const keep = new Set(to.map(r => r.id))
    for (const [id, line] of this.lines) if (!keep.has(id)) { line.remove(); this.lines.delete(id) }
    for (const r of to) {
      let line = this.lines.get(r.id)
      if (!line) {
        line = document.createElementNS('http://www.w3.org/2000/svg', 'line')
        line.setAttribute('data-line', r.id)
        g.appendChild(line)
        this.lines.set(r.id, line)
      }
      line.setAttribute('x1', String(r1(from!.pos!.x))); line.setAttribute('y1', String(r1(from!.pos!.y)))
      line.setAttribute('x2', String(r1(r.pos!.x))); line.setAttribute('y2', String(r1(r.pos!.y)))
    }
  }

  // ── A drag counts ────────────────────────────────────────────
  private padHeld(key: string) { return !!(this.padDrag && this.padDrag.key === key) }
  private handling(key: string) {
    if (this.padHeld(key)) return true
    for (const r of this.cats.values()) if (r.group === key && r.drag) return true
    return false
  }
  private massOf(rec: Rec) { return FEEL.BODY[rec.facts.kind].mass }
  private startBody(rec: Rec, armed: boolean) {
    // In the gate, or coming out of it: it walks back from there on its own.
    if (rec.gate) return
    if (!rec.body) {
      const p = rec.pos ?? rec.sl ?? { x: rec.slot.tx, y: rec.slot.ty }
      rec.body = { x: p.x, y: p.y, vx: 0, vy: 0, armed, done: false }
      rec.wan = null; rec.hop = null; rec.away = null
    }
    rec.body.armed = armed
    rec.body.done = false
  }
  private dropBody(rec: Rec, now: number) {
    const b = rec.body
    rec.hold = false
    if (!b) return
    const z = rec.slot.tz
    rec.slot = tw(b.x, b.y, b.x, b.y, 0, now, z, z)
    rec.body = null
  }
  /** Mass springs, one step (pixels; top speed and acceleration from bodies). Those waiting to gather stay where they are. */
  private bodyStep(rec: Rec, sl: { x: number; y: number; z: number }, dt: number) {
    const b = rec.body!
    const size = sl.z
    if (rec.hold) { b.vx = 0; b.vy = 0; b.done = false; return }
    const pd = this.padHeld(rec.group) ? this.padDrag : null
    const gx = sl.x + (pd ? pd.dx : 0), gy = sl.y + (pd ? pd.dy : 0)
    if (reduced()) { b.x = gx; b.y = gy; b.vx = 0; b.vy = 0; b.done = !pd && b.armed; return }
    const P = FEEL.BODY[rec.facts.kind]
    const w = Math.sqrt(FEEL.PULL_K / P.mass), c = 2 * P.zeta * w, vmax = P.vmax * size, amax = P.vmax * w * 1.5 * size
    const steps = Math.ceil(dt * 120 - 1e-6) || 1, h = dt / steps
    for (let k = 0; k < steps; k += 1) {
      let ax = w * w * (gx - b.x) - c * b.vx, ay = w * w * (gy - b.y) - c * b.vy
      const a = Math.hypot(ax, ay)
      if (a > amax) { ax *= amax / a; ay *= amax / a }
      b.vx += ax * h; b.vy += ay * h
      const v = Math.hypot(b.vx, b.vy)
      if (v > vmax) { b.vx *= vmax / v; b.vy *= vmax / v }
      b.x += b.vx * h; b.y += b.vy * h
    }
    b.done = !pd && b.armed && Math.hypot(gx - b.x, gy - b.y) < 0.6 && Math.hypot(b.vx, b.vy) < 4
  }
  /** One dragged away joins its pad again once near anyone of its group on it; where none is, the heaviest first. */
  private rejoin(list: Rec[]) {
    const cand = list.filter(r => !r.attached && !r.leaving && r.body && !r.hold && !r.drag && r.anc)
    if (!cand.length) return
    const att = list.filter(r => r.attached && !r.leaving && r.anc)
    const attach = (r: Rec) => { r.attached = true; if (r.carry) r.carry.merging = true; att.push(r) }
    if (!att.length) attach(cand.slice().sort((a, b) => this.massOf(b) - this.massOf(a))[0]!)
    for (const r of cand) if (!r.attached && att.some(a => dist(a.anc!, r.anc!) < FEEL.REJOIN_NEAR * r.sl!.z)) attach(r)
  }
  /** Gather a group: where its familiars are now, weighed by say, is where its cells (weighed the same) come to lie. */
  private regroup(key: string) {
    const L = this.scene?.layout
    const cl = L?.clusters.find(c => c.key === key)
    const recs = [...this.cats.values()].filter(r => r.group === key && !r.leaving && !r.gate && r.anc)
    // Nothing to gather after all: the group is out of the user's hand all the same (what waited for that may follow).
    if (!L || !cl || !recs.length) { this.host.released?.(); return }
    const say = sayWeights(recs.map(r => ({ id: r.id, kind: r.facts.kind, held: r.hold })))
    const at = new Map(recs.map(r => [r.id, r.anc!] as const))
    const gathered = gatherAt(L, cl.spots, at, say)
    if (!gathered) { this.host.released?.(); return }
    this.settled[key] = { x: gathered.at.x, y: gathered.at.y, say: Object.fromEntries(say) }
    this.commit(key, gathered.o)
  }
  /** Set a group in its new place: from now on the scale stays and the others make room for it. */
  private commit(key: string, o: Pt, snapping = true) {
    const L = this.scene!.layout
    const memory = this.host.memory
    if (!memory.manual) memory.manual = { s: L.s, mx: L.mx, my: L.my, h: L.H }
    // Let go near another group (where it comes to stand, inside the canvas): it moves up against it.
    const hot = L.clusters.find(c => c.key === key)
    if (hot && snapping) {
      const others = L.clusters.filter(c => c !== hot).map(c => ({ ...c, o: memory.pos[c.key] ?? c.o }))
      // Inside the canvas as it is drawn now (drawn smaller than the user left it, where the window got narrower).
      const probe = { ...hot, o: { x: o.x, y: o.y } }
      keepInside(probe, L.W, L.H, L.s, L.mx, L.my)
      o = { x: probe.o.x, y: probe.o.y }
      const snap = snapShift(probe, others)
      this.lastSnap = { key, gaps: Object.fromEntries(others.map(c => [c.key, +gapBetween(probe, c).gap.toFixed(3)])), to: snap?.to ?? null }
      if (snap) { o = { x: o.x + snap.dx, y: o.y + snap.dy } }
    }
    memory.pos[key] = o
    memory.hot = key
    this.regroupAt.delete(key)
    for (const r of this.cats.values()) {
      if (r.group !== key || r.leaving || r.drag || !r.sl) continue
      this.startBody(r, false)
      r.hold = false
    }
    this.host.relayout()
    this.host.moved(key)
    this.kick()
  }

  /** Arrow keys on a familiar move its whole group a step. */
  nudge(id: string, dx: number, dy: number) {
    const rec = this.cats.get(id)
    const L = this.scene?.layout
    if (!rec || !L || !this.canEdit() || rec.facts.still) return
    const was = this.host.memory.pos[rec.group] ?? L.clusters.find(c => c.key === rec.group)?.o
    if (!was) return
    for (const r of this.cats.values()) if (r.group === rec.group && !r.leaving && r.sl) this.startBody(r, true)
    // A step of the keys is no drop: it does not move up against a group near it (or a group could never be stepped away).
    this.commit(rec.group, { x: was.x + dx * FEEL.NUDGE, y: was.y + dy * FEEL.NUDGE }, false)
  }

  private endDrags: (() => void) | null = null
  private cancelDrag: (() => void) | null = null

  /** Pressing a pad: a click opens what it is of (the page's business); a drag moves the whole group, each by its mass. */
  padDown(key: string, e: PointerEvent) {
    if (e.button !== 0 || !this.scene || !this.canEdit() || this.endDrags || this.inGate?.gate?.phase === 'in') return
    const start = { x: e.clientX, y: e.clientY }
    const pointer = e.pointerId
    let dragging = false
    const move = (ev: PointerEvent) => {
      if (ev.pointerId !== pointer) return
      const dx = ev.clientX - start.x, dy = ev.clientY - start.y
      if (!dragging && Math.hypot(dx, dy) < FEEL.DRAG_PX) return
      if (!dragging) {
        dragging = true
        this.setTip(null)
        this.padDrag = { key, dx: 0, dy: 0 }
        this.host.world.classList.add('is-moving-pad')
        for (const r of this.cats.values()) if (r.group === key && !r.leaving && !r.drag && r.sl) this.startBody(r, true)
      }
      this.padDrag!.dx = dx; this.padDrag!.dy = dy
      this.kick()
    }
    const finish = (commit: boolean) => {
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
      window.removeEventListener('pointercancel', cancel)
      this.endDrags = null
      this.cancelDrag = null
      if (!dragging) return
      this.movedAt = performance.now()
      const d = this.padDrag!
      const L = this.scene?.layout
      this.padDrag = null
      this.host.world.classList.remove('is-moving-pad')
      const o0 = this.host.memory.pos[key] ?? L?.clusters.find(c => c.key === key)?.o
      if (o0 && L) {
        if (!commit) { for (const r of this.cats.values()) if (r.group === key && r.body) r.body.armed = true; this.kick() }
        else this.commit(key, { x: o0.x + d.dx / L.s, y: o0.y + d.dy / L.s })
      }
      this.host.released?.()
    }
    const up = (ev: PointerEvent) => { if (ev.pointerId === pointer) finish(true) }
    const cancel = (ev: PointerEvent) => { if (ev.pointerId === pointer) finish(false) }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
    window.addEventListener('pointercancel', cancel)
    this.endDrags = () => finish(false)
    this.cancelDrag = () => finish(false)
  }

  /** Pressing a familiar: a click opens it (the page's business); a drag carries it; let go, it waits for its group to gather. */
  catDown(id: string, e: PointerEvent) {
    const rec = this.cats.get(id)
    if (e.button !== 0 || !rec || rec.leaving || rec.facts.still || !this.canEdit() || !this.scene || this.endDrags || rec.gate || this.inGate?.gate?.phase === 'in') return
    const start = { x: e.clientX, y: e.clientY }
    const pointer = e.pointerId
    let dragging = false
    let near: GateNear = 'far'
    let glow = 0
    // One picked up where the gate opens is not in it yet: it is once it was out of the mouth and came back. One that
    // stood outside, and only hangs in there by being picked up, also is once the hand took it some way.
    let wasOut = false
    let stoodOut = false
    /** Where its body is with the hand there: it hangs below it. */
    const hangs = (hand: Pt): Pt => {
      const r = this.host.world.getBoundingClientRect()
      return { x: hand.x - r.left, y: hand.y - r.top + this.sizeOf(rec) * 0.35 }
    }
    /** How far a body is from the middle of the mouth, in mouths. */
    const outOf = (mouth: Mouth | null, at: Pt) => (mouth ? Math.hypot((at.x - mouth.x) / mouth.rx, (at.y - mouth.y) / mouth.ry) : Infinity)
    /** Put it under the hand, and say how near the gate its body (not the pointer) is then. */
    const carry = (ev: PointerEvent) => {
      rec.drag = hangs({ x: ev.clientX, y: ev.clientY })
      const mouth = rec.facts.partable ? this.host.gateMouth() : null
      const away = outOf(mouth, rec.drag)
      const taken = mouth ? Math.hypot((ev.clientX - start.x) / mouth.rx, (ev.clientY - start.y) / mouth.ry) : 0
      if (away > FEEL.GATE_OUT || (stoodOut && taken >= FEEL.GATE_TAKEN)) wasOut = true
      // While somebody else goes through it is as if there were no gate: it takes nobody, and does not stir.
      const d = this.gateWasBusy ? Infinity : away
      const [gone, whole] = FEEL.GATE_BARE
      rec.bare = clamp((d - gone) / (whole - gone), 0, 1)
      const now: GateNear = wasOut && d <= (near === 'in' ? FEEL.GATE_OUT : FEEL.GATE_IN) ? 'in' : d <= FEEL.GATE_NEAR ? 'near' : 'far'
      rec.over = now === 'in' ? mouth : null
      // In twentieths: fine enough to be seen as one, and the page is not told of every pixel.
      const [from, full] = FEEL.GATE_GLOW
      const light = now === 'in' ? 1 : Math.round(clamp((from - d) / (from - full), 0, 1) * 20) / 20
      if (now !== near || light !== glow) { near = now; glow = light; this.host.gateAt(now, light) }
    }
    const move = (ev: PointerEvent) => {
      if (ev.pointerId !== pointer) return
      const dx = ev.clientX - start.x, dy = ev.clientY - start.y
      if (!dragging && Math.hypot(dx, dy) < FEEL.DRAG_PX) return
      if (!dragging) {
        dragging = true
        this.setTip(null)
        rec.wan = null; rec.hop = null; rec.away = null; rec.body = null; rec.hold = false
        // Where it stood, and where it hangs as it is picked up: not where the first move takes it, since a quick hand
        // may be in the mouth with that already.
        const mouth = this.host.gateMouth()
        stoodOut = !!rec.pos && outOf(mouth, rec.pos) > FEEL.GATE_OUT
        wasOut = stoodOut && outOf(mouth, hangs(start)) > FEEL.GATE_OUT
        // The group's gathering (for one let go a moment ago) waits while this one is held (`handling`); it
        // starts anew once this one is let go, and goes on as it was where this drag is called off.
        this.heldId = id
      }
      carry(ev)
      this.host.held(id, clamp(dx * 0.04, -8, 8))
      this.kick()
    }
    const finish = (how: 'drop' | 'cancel', ev?: PointerEvent) => {
      if (ev && ev.pointerId !== pointer) return
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
      window.removeEventListener('pointercancel', cancel)
      this.endDrags = null
      this.cancelDrag = null
      if (!dragging) return
      this.heldId = null
      const now = performance.now()
      this.movedAt = now
      if (how === 'drop' && ev) carry(ev)
      const mouth = how === 'drop' && !rec.leaving ? rec.over : null
      rec.over = null
      rec.bare = 1
      if (mouth && rec.pos) {
        // Let go in the gate's mouth: it is drawn in, and only then the user is asked. Held as it was until then.
        rec.gate = { phase: 'in', t0: now, x: rec.pos.x, y: rec.pos.y, size: rec.pos.size, mouth }
        rec.pull = 0
        rec.attached = false
        if (rec.carry) rec.carry.closing = true
        rec.drag = null
        this.inGate = rec
        this.host.gateTook(id, false)
        this.tellGate()
        this.kick()
        this.host.released?.()
        return
      }
      this.host.held(null, 0)
      if (glow || near !== 'far') this.host.gateAt('far', 0)
      if (rec.drag && rec.sl) {
        // Left where it was let go (with its small pad), waiting for its group to gather; meanwhile
        // another of it can be dragged away. Called off: it walks back.
        rec.body = { x: rec.drag.x, y: rec.drag.y, vx: 0, vy: 0, armed: true, done: false }
        if (how === 'drop' && !rec.leaving) {
          rec.hold = true
          this.regroupAt.set(rec.group, now + FEEL.REGROUP_WAIT * 1000)
        }
      }
      rec.drag = null
      this.release(rec)
      this.kick()
      this.host.released?.()
    }
    const up = (ev: PointerEvent) => finish('drop', ev)
    const cancel = (ev: PointerEvent) => finish('cancel', ev)
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
    window.addEventListener('pointercancel', cancel)
    this.endDrags = () => finish('cancel')
    this.cancelDrag = () => finish('cancel')
  }

  // ── Small tools ──────────────────────────────────────────────
  /** How large it is, whatever the gate makes of it for a moment. */
  private sizeOf(rec: Rec) { return rec.sl?.z ?? this.scene!.layout.s }
  private readTempo() {
    const cs = getComputedStyle(this.host.world)
    const slow = cs.getPropertyValue('--nk-t-slow').trim()
    const ease = cs.getPropertyValue('--nk-ease').trim()
    if (slow + ease === this.tempo.key) return
    this.tempo.key = slow + ease
    const ms = /ms$/.test(slow) ? parseFloat(slow) : parseFloat(slow) * 1000
    this.tempo.walk = (ms || 560) * 2.5
    const m = ease.match(/cubic-bezier\(([^)]+)\)/)
    const nums = m ? m[1]!.split(',').map(parseFloat) : []
    this.tempo.ease = nums.length === 4 && nums.every(Number.isFinite) ? bezier(nums[0]!, nums[1]!, nums[2]!, nums[3]!) : (p: number) => p
  }
  private twAt(t: Tween, now: number) {
    const p = t.dur > 0 ? clamp((now - t.t0) / t.dur, 0, 1) : 1
    const e = (t.ease || this.tempo.ease)(p)
    return { x: t.fx + (t.tx - t.fx) * e, y: t.fy + (t.ty - t.fy) * e, z: t.fz + (t.tz - t.fz) * e, done: p >= 1 }
  }
  private edgePoint(c: { x: number; y: number; size: number }, W: number, H: number): Pt {
    const d = [c.x, W - c.x, c.y, H - c.y]
    const k = d.indexOf(Math.min(...d))
    const out = { x: c.x, y: c.y }
    if (k === 0) out.x = -c.size; else if (k === 1) out.x = W + c.size; else if (k === 2) out.y = -c.size; else out.y = H + c.size
    return out
  }
}

/** Where a point of the page is in the world of a layout (for tests). */
export const pageToWorld = (L: Layout, p: Pt) => toWorld(L, p)
