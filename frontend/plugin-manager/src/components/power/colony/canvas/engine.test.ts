// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { arrange, newMemory } from './arrange'
import type { Group, Memory } from './arrange'
import { ColonyEngine } from './engine'
import { catTransform } from './paint'
import type { CatFacts, EngineHost, Scene } from './engine'

/** The frame loop on its own: a host made of plain elements, frames run by hand. */
let frames: Array<FrameRequestCallback>
let clock = 0
beforeEach(() => {
  frames = []
  clock = 1000
  vi.spyOn(performance, 'now').mockImplementation(() => clock)
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { frames.push(cb); return frames.length })
  vi.stubGlobal('cancelAnimationFrame', () => {})
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
})
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); document.body.innerHTML = '' })

const ONE: Group[] = [{
  key: 'p', loose: false, tag: { w: 90, h: 26 },
  bodies: [
    { id: 'lead', leader: true, parent: null, mood: 'busy' },
    { id: 'a', leader: false, parent: 'lead', mood: 'busy' },
    { id: 'b', leader: false, parent: 'lead', mood: 'busy' },
  ],
}]
const TWO: Group[] = [...ONE, { key: 'q', loose: false, tag: { w: 90, h: 26 }, bodies: [{ id: 'q1', leader: true, parent: null, mood: 'idle' }, { id: 'q2', leader: false, parent: 'q1', mood: 'idle' }] }]

function colony(groups: Group[] = ONE, size = { W: 1000, H: 600 }) {
  const world = document.createElement('div')
  document.body.append(world)
  const memory: Memory = newMemory()
  const bodies = groups.flatMap(g => g.bodies)
  const els = new Map(bodies.map(b => {
    const el = document.createElement('div')
    el.innerHTML = '<span data-wander><span data-face></span></span>'
    world.append(el)
    return [b.id, el] as const
  }))
  const facts = new Map<string, CatFacts>(bodies.map(b => [b.id, { kind: b.leader ? 'lead' : 'member', mood: b.mood, still: false, partable: true, related: [] }]))
  const scene = (shown = groups): Scene => ({ layout: arrange({ groups: shown, W: size.W, H: size.H, ask: null }, memory), facts, bubble: null, tags: new Map() })
  const told = { released: 0, moved: 0 }
  const host: EngineHost = {
    world, memory, released: () => { told.released += 1 },
    catEl: id => els.get(id) ?? null, padEl: () => null, tagEl: () => null, hangers: () => [], bubbleEl: () => null, tipEl: () => null,
    linesEl: () => null, gateMouth: () => null, held() {}, gateAt() {}, gateTook() {}, gateGulp() {}, gateBusy() {}, parted() {}, moved: () => { told.moved += 1 }, gone() {},
    relayout: () => engine.setScene(scene()),
  }
  const engine = new ColonyEngine(host)
  engine.setScene(scene())
  return { engine, world, memory, host, size, told, els, scene }
}

/** Run the frames asked for, `ms` apart, as many as `count`. */
function run(count: number, ms = 16) {
  for (let i = 0; i < count && frames.length; i += 1) {
    clock += ms
    const next = frames.shift()!
    next(clock)
  }
}

const pointer = (type: string, x: number, y: number) =>
  window.dispatchEvent(Object.assign(new Event(type), { clientX: x, clientY: y, pointerId: 1, button: 0 }))

describe('the frame loop', () => {
  it('steps a group away from one it was put against with the keys, step after step', () => {
    const { engine, memory, host } = colony(TWO)
    run(2)
    // Drawn at half the scale, both groups in the middle with room all round; the two lie close together.
    const s = engine.debug().s / 2
    memory.manual = { s, mx: 0, my: 0, h: 600 }
    memory.pos.p = { x: -1.2, y: 0 }
    memory.pos.q = { x: 1.2, y: 0 }
    memory.hot = 'p'
    host.relayout()
    const gap = () => engine.gapOf('p', 'q')!
    expect(gap()).toBeLessThan(1)
    // Steps of the keys away from it (each 0.3 of a body): the gap grows each time, not put back against it.
    const g0 = gap()
    engine.nudge('lead', -1, 0)
    const g1 = gap()
    engine.nudge('lead', -1, 0)
    expect(g1).toBeGreaterThan(g0 + 0.2)
    expect(gap()).toBeGreaterThan(g1 + 0.2)
  })

  it('asks for one frame at a time, also in the frame where a group gathers and is laid out anew', () => {
    const { engine } = colony()
    run(3)
    expect(frames.length).toBe(1)
    const at = engine.debug().cats.find(c => c.id === 'lead')!
    // The leader is dragged away and let go: a second later its group gathers, inside a frame.
    engine.catDown('lead', Object.assign(new Event('pointerdown'), { clientX: at.x, clientY: at.y, pointerId: 1, button: 0 }) as PointerEvent)
    pointer('pointermove', at.x + 10, at.y)
    pointer('pointermove', at.x + 200, at.y)
    pointer('pointerup', at.x + 200, at.y)
    expect(engine.debug().pending).toEqual(['p'])
    run(1, 1200)
    expect(engine.debug().pending).toEqual([])
    // Laid out anew in that frame (which asked for the next one): still a single frame asked for.
    expect(frames.length).toBe(1)
    run(5)
    expect(frames.length).toBe(1)
  })

  it('lets a group let go a moment ago gather though another of it was picked up and the drag called off', () => {
    const { engine } = colony()
    run(2)
    const cats = engine.debug().cats
    const a = cats.find(c => c.id === 'a')!, b = cats.find(c => c.id === 'b')!
    engine.catDown('a', Object.assign(new Event('pointerdown'), { clientX: a.x, clientY: a.y, pointerId: 1, button: 0 }) as PointerEvent)
    pointer('pointermove', a.x + 10, a.y)
    pointer('pointermove', a.x + 250, a.y)
    pointer('pointerup', a.x + 250, a.y)
    expect(engine.debug().pending).toEqual(['p'])
    // Another of the group picked up, and that drag called off by the browser.
    engine.catDown('b', Object.assign(new Event('pointerdown'), { clientX: b.x, clientY: b.y, pointerId: 1, button: 0 }) as PointerEvent)
    pointer('pointermove', b.x + 10, b.y)
    pointer('pointercancel', b.x + 10, b.y)
    run(1, 1200)
    expect(engine.debug().pending).toEqual([])
    expect(engine.debug().cats.find(c => c.id === 'a')!.hold).toBe(false)
  })

  it('gathers nothing let go a moment before the user tidied up', () => {
    const { engine } = colony()
    run(2)
    const a = engine.debug().cats.find(c => c.id === 'a')!
    engine.catDown('a', Object.assign(new Event('pointerdown'), { clientX: a.x, clientY: a.y, pointerId: 1, button: 0 }) as PointerEvent)
    pointer('pointermove', a.x + 10, a.y)
    pointer('pointermove', a.x + 250, a.y)
    pointer('pointerup', a.x + 250, a.y)
    expect(engine.debug().pending).toEqual(['p'])
    engine.forgetMoves()
    run(1, 1200)
    run(3)
    // Nothing put anywhere by the user: the layout stays worked out, and the one let go walks back.
    expect(engine.debug().manual).toBe(false)
    expect(engine.debug().cats.find(c => c.id === 'a')!.hold).toBe(false)
  })

  it('gathers nothing let go a moment before what happened is replayed, and keeps no place from the replay', () => {
    const { engine, host, told } = colony(TWO)
    run(2)
    const a = engine.debug().cats.find(c => c.id === 'a')!
    engine.catDown('a', Object.assign(new Event('pointerdown'), { clientX: a.x, clientY: a.y, pointerId: 1, button: 0 }) as PointerEvent)
    pointer('pointermove', a.x + 10, a.y)
    pointer('pointermove', a.x + 250, a.y)
    pointer('pointerup', a.x + 250, a.y)
    expect(engine.debug().pending).toEqual(['p'])
    // The replay begins (the page freezes the colony, then lays out what is replayed) before the group gathered.
    engine.setFrozen(true)
    host.relayout()
    run(1, 1200)
    run(3)
    expect(engine.debug().pending).toEqual([])
    expect(told.moved).toBe(0)
    expect(engine.debug().manual).toBe(false)
    expect(engine.debug().cats.find(c => c.id === 'a')!.hold).toBe(false)
  })

  it('puts one that came back while still walking off where it belongs, walking back from where it got to', () => {
    const { engine, host, els, scene } = colony()
    engine.pauseLife(true)
    run(2)
    const el = els.get('b')!
    const at = () => el.style.transform.match(/translate\(([-\d.]+)px, ([-\d.]+)px\)/)!.slice(1).map(Number)
    // Gone from the scene (the page keeps its element while it walks off), and back before it is out.
    engine.setScene(scene([{ ...ONE[0]!, bodies: ONE[0]!.bodies.filter(b => b.id !== 'b') }]))
    run(20)
    const [x0, y0] = at()
    host.relayout()
    run(1)
    const [x1, y1] = at()
    expect(Math.hypot(x1! - x0!, y1! - y0!)).toBeLessThan(20)
    run(30)
    const [x2, y2] = at()
    run(400)
    const b = engine.debug().cats.find(c => c.id === 'b')!
    expect(el.style.transform).toBe(catTransform(b.x, b.y, b.size))
    // On its way back meanwhile, not still walking off.
    const [xf, yf] = at()
    expect(Math.hypot(x2! - xf!, y2! - yf!)).toBeLessThan(Math.hypot(x0! - xf!, y0! - yf!))
  })

  it('draws the pad of a group that came back while it was still shrinking away, and comes to rest', () => {
    const { engine, host, world, scene } = colony(TWO)
    const paths = new Map(TWO.map((g) => {
      const path = document.createElementNS('http://www.w3.org/2000/svg', 'path') as unknown as SVGPathElement
      world.append(path)
      return [g.key, path] as const
    }))
    host.padEl = key => paths.get(key) ?? null
    engine.setFrozen(true)
    host.relayout()
    run(600)
    const wide = () => {
      const xs = [...(paths.get('q')!.getAttribute('d') ?? '').matchAll(/(-?[\d.]+)[ ,](-?[\d.]+)/g)].map(m => Number(m[1]))
      return Math.max(...xs) - Math.min(...xs)
    }
    const was = wide()
    expect(was).toBeGreaterThan(50)
    // Gone from what is replayed (the page keeps the pad's element a while), and back before it is out.
    engine.setScene(scene(ONE))
    run(6)
    expect(wide()).toBeLessThan(was)
    host.relayout()
    run(600)
    expect(wide()).toBeGreaterThan(was * 0.8)
    // Nothing is left that asks for frames.
    expect(engine.running).toBe(false)
  })

  it('lets a group be dropped anywhere in the canvas as drawn now, though drawn smaller since the window got narrower', () => {
    const { engine, memory, host, size } = colony()
    run(2)
    memory.manual = { s: 160, mx: 0, my: 0, h: 600 }
    memory.pos.p = { x: 0, y: 0 }
    memory.hot = 'p'
    size.W = 390
    host.relayout()
    const s = engine.debug().s
    expect(s).toBeLessThan(160)
    // Its pad dragged down by 210 pixels: room enough below as it is drawn now (not as it was drawn before).
    engine.padDown('p', Object.assign(new Event('pointerdown'), { clientX: 100, clientY: 100, pointerId: 1, button: 0 }) as PointerEvent)
    pointer('pointermove', 100, 110)
    pointer('pointermove', 100, 310)
    pointer('pointerup', 100, 310)
    expect(memory.pos.p!.y).toBeCloseTo(210 / s, 1)
  })

  it('moves nothing while moving is held back, and opens up again', () => {
    const { engine } = colony()
    run(2)
    engine.setEditable(false)
    expect(engine.canEdit()).toBe(false)
    engine.nudge('lead', 1, 0)
    engine.padDown('p', Object.assign(new Event('pointerdown'), { clientX: 100, clientY: 100, pointerId: 1, button: 0 }) as PointerEvent)
    pointer('pointermove', 160, 100)
    pointer('pointerup', 160, 100)
    expect(engine.debug().manual).toBe(false)
    engine.setEditable(true)
    engine.nudge('lead', 1, 0)
    expect(engine.debug().manual).toBe(true)
  })

  it('says the group is out of hand where it was to gather but there is nothing left to gather', () => {
    const { engine, told, memory } = colony()
    run(2)
    const a = engine.debug().cats.find(c => c.id === 'a')!
    engine.catDown('a', Object.assign(new Event('pointerdown'), { clientX: a.x, clientY: a.y, pointerId: 1, button: 0 }) as PointerEvent)
    pointer('pointermove', a.x + 10, a.y)
    pointer('pointermove', a.x + 250, a.y)
    pointer('pointerup', a.x + 250, a.y)
    const afterDrop = told.released
    // The group goes before it gathers (its project put away elsewhere).
    engine.setScene({ layout: arrange({ groups: [], W: 1000, H: 600, ask: null }, memory), facts: new Map(), bubble: null, tags: new Map() })
    run(1, 1200)
    expect(engine.debug().pending).toEqual([])
    expect(told.released).toBeGreaterThan(afterDrop)
  })

  it('moves a group dragged by its pad only with the pointer that pressed it', () => {
    const { engine } = colony()
    run(2)
    engine.padDown('p', Object.assign(new Event('pointerdown'), { clientX: 100, clientY: 100, pointerId: 1, button: 0 }) as PointerEvent)
    // Another finger lifts: nothing is let go.
    window.dispatchEvent(Object.assign(new Event('pointermove'), { clientX: 300, clientY: 100, pointerId: 2, button: 0 }))
    window.dispatchEvent(Object.assign(new Event('pointerup'), { clientX: 300, clientY: 100, pointerId: 2, button: 0 }))
    expect(engine.debug().manual).toBe(false)
    pointer('pointermove', 150, 100)
    pointer('pointerup', 150, 100)
    expect(engine.debug().manual).toBe(true)
  })

  // The gate: its mouth in the corner, 60 by 80 around (900, 480).
  const MOUTH = { x: 900, y: 480, rx: 60, ry: 80 }
  /** One that is dragged with a gate there, and all that is said of the gate. */
  function gated() {
    const made = colony(TWO)
    const said = { near: [] as string[], glow: [] as number[], took: [] as Array<[string | null, boolean]>, busy: [] as boolean[], gulps: 0, held: [] as Array<string | null>, parted: [] as string[], gone: [] as string[] }
    Object.assign(made.host, {
      gateMouth: () => ({ ...MOUTH }), gateAt: (how: string, glow: number) => { if (said.near.at(-1) !== how) said.near.push(how); said.glow.push(glow) }, gateTook: (id: string | null, inside: boolean) => said.took.push([id, inside]),
      gateGulp: () => { said.gulps += 1 }, gateBusy: (on: boolean) => said.busy.push(on), held: (id: string | null) => said.held.push(id), parted: (id: string) => said.parted.push(id), gone: (id: string) => said.gone.push(id),
    } satisfies Partial<EngineHost>)
    made.engine.pauseLife(true)
    run(2)
    const cat = (id: string) => made.engine.debug().cats.find(c => c.id === id)!
    /** The hand holds it above the middle of its body: where the hand is for its body to be at a point. */
    const handFor = (id: string, x: number, y: number) => [x, y - cat(id).size * 0.35] as const
    const pick = (id: string, at: readonly [number, number]) => made.engine.catDown(id, { button: 0, pointerId: 1, clientX: at[0], clientY: at[1] } as PointerEvent)
    return { ...made, said, cat, handFor, pick }
  }

  it('lets a familiar into the gate by where its body is, not by where the pointer is', () => {
    const { said, handFor, pick, cat } = gated()
    const reach = cat('a').size * 0.35
    expect(reach).toBeGreaterThan(20)
    pick('a', [300, 200])
    pointer('pointermove', 320, 210)
    run(2)
    // The pointer in the middle of the lower half of the mouth: the body hangs below it, out of the mouth.
    const [x, y] = [MOUTH.x, MOUTH.y + MOUTH.ry - 4]
    pointer('pointermove', x, y)
    run(2)
    expect(cat('a').y).toBeGreaterThan(MOUTH.y + MOUTH.ry)
    expect(said.near.at(-1)).toBe('near')
    pointer('pointerup', x, y)
    run(60)
    expect(said.parted).toEqual([])
    // The pointer above the mouth, the body in it: let go there, it goes in.
    pick('b', [300, 200])
    pointer('pointermove', 320, 210)
    const above = handFor('b', MOUTH.x, MOUTH.y - MOUTH.ry + 4)
    expect(above[1]).toBeLessThan(MOUTH.y - MOUTH.ry)
    pointer('pointermove', ...above)
    run(2)
    expect(said.near.at(-1)).toBe('in')
    pointer('pointerup', ...above)
    run(60)
    expect(said.parted).toEqual(['b'])
  })

  it('does not flicker at the rim of the gate, and one that stands in its mouth is not in it before it was out', () => {
    const { host, said, cat, pick } = gated()
    // The gate opens where the familiar stands.
    const here = { x: cat('a').x, y: cat('a').y, rx: 60, ry: 80 }
    host.gateMouth = () => ({ ...here })
    const at = (d: number) => [here.x - here.rx * d, here.y - cat('a').size * 0.35] as const
    pick('a', at(0.2))
    pointer('pointermove', ...at(0.5))
    pointer('pointermove', ...at(0.3))
    expect(said.near).toEqual(['near'])
    pointer('pointermove', ...at(1.3))
    pointer('pointermove', ...at(0.95))
    pointer('pointermove', ...at(1.1))
    pointer('pointermove', ...at(0.95))
    expect(said.near).toEqual(['near', 'in'])
    pointer('pointermove', ...at(1.3))
    // The gate is met by more light the nearer it comes, not all at once.
    said.glow.length = 0
    for (const d of [4, 3, 2.4, 1.8, 1.25]) pointer('pointermove', ...at(d))
    expect(said.glow).toEqual([...said.glow].sort((a, b) => a - b))
    expect(new Set(said.glow).size).toBe(5)
    pointer('pointermove', ...at(4))
    expect(said.glow.at(-1)).toBe(0)
    expect(said.near).toEqual(['near', 'in', 'near', 'far', 'near', 'far'])
    pointer('pointercancel', ...at(4))
  })

  it('takes the small pad from under one that comes to the gate, and gives it back further away', () => {
    const { engine, host, world, handFor, pick } = gated()
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path') as unknown as SVGPathElement
    world.append(path)
    host.padEl = key => (key === 'p' ? path : null)
    host.relayout()
    /** How wide the last ring of the path is: the small pad's. */
    const wide = () => {
      const xs = path.getAttribute('d')!.split('M').at(-1)!.match(/-?[\d.]+/g)!.map(Number).filter((_, i) => i % 2 === 0)
      return Math.max(...xs) - Math.min(...xs)
    }
    // From the far side of the gate, a long way from its group: torn from its pad, with a small one of its own.
    const at = (d: number) => handFor('a', MOUTH.x + MOUTH.rx * d, MOUTH.y)
    pick('a', [300, 200])
    pointer('pointermove', 320, 210)
    pointer('pointermove', ...at(5))
    run(90)
    expect(engine.debug().cats.find(c => c.id === 'a')!.carry).toBe(true)
    const whole = wide()
    expect(whole).toBeGreaterThan(30)
    pointer('pointermove', ...at(2.4))
    run(90)
    expect(wide()).toBeLessThan(4)
    pointer('pointermove', ...at(5))
    run(90)
    expect(wide()).toBeCloseTo(whole, 0)
    pointer('pointercancel', ...at(5))
  })

  it('draws the one let go in the gate in before it asks, keeps it there, and lets it out again when it is not put away', () => {
    const { engine, said, handFor, pick, cat, els } = gated()
    const home = engine.debug().targets.a!
    const size = cat('a').size
    pick('a', [300, 200])
    pointer('pointermove', 320, 210)
    pointer('pointermove', ...handFor('a', MOUTH.x - 20, MOUTH.y))
    run(30)
    // In the hand and in the mouth: a little smaller, a little further in than the hand has it.
    expect(cat('a').size).toBeLessThan(size * 0.85)
    expect(cat('a').x).toBeGreaterThan(MOUTH.x - 20)
    pointer('pointerup', ...[MOUTH.x - 20, MOUTH.y - size * 0.35])
    run(8)
    expect(said.took).toEqual([['a', false]])
    expect(said.busy).toEqual([true])
    expect(said.parted).toEqual([])
    // Held as it was until it is in: only then nobody is held, and the user is asked.
    expect(said.held.at(-1)).toBe('a')
    run(25)
    // In, and the gate is seen to swallow it before the page is dimmed for the question.
    expect(said.took.at(-1)).toEqual(['a', true])
    expect(said.parted).toEqual([])
    run(20)
    expect(said.parted).toEqual(['a'])
    expect(said.held.at(-1)).toBeNull()
    expect(said.took.at(-1)).toEqual(['a', true])
    expect(said.gulps).toBe(1)
    expect(cat('a')).toMatchObject({ x: MOUTH.x, y: MOUTH.y, attached: false })
    expect(cat('a').size).toBeLessThan(size * 0.1)
    // While the user is asked: its group gathers nowhere, and it stays.
    run(60)
    expect(engine.debug().pending).toEqual([])
    expect(cat('a').x).toBe(MOUTH.x)
    engine.giveBack()
    run(32)
    // Out of it, and still before the gate, which only now closes.
    expect(said.took.at(-1)).toEqual([null, false])
    expect(cat('a').body).toBe(true)
    expect(els.get('a')!.style.zIndex).toBe('9999')
    run(200)
    expect(els.get('a')!.style.zIndex).toBe(String(Math.round(cat('a').y)))
    expect(said.busy).toEqual([true, false])
    expect(said.gulps).toBe(2)
    expect(cat('a')).toMatchObject({ attached: true, body: false, size })
    expect(Math.hypot(cat('a').x - home.x, cat('a').y - home.y)).toBeLessThan(2)
    expect(engine.debug().manual).toBe(false)
  })

  it('takes the others of a project that is put away through the gate too, and nobody else', () => {
    const { engine, said, handFor, pick, scene, els } = gated()
    pick('a', [300, 200])
    pointer('pointermove', 320, 210)
    pointer('pointermove', ...handFor('a', MOUTH.x, MOUTH.y))
    pointer('pointerup', ...handFor('a', MOUTH.x, MOUTH.y))
    run(60)
    engine.setScene(scene([TWO[1]!]))
    // The one inside is gone at once; the rest are still on their way, and the gate is open for them.
    expect(said.gone).toEqual(['a'])
    expect(said.busy).toEqual([true])
    run(400)
    expect([...said.gone].sort()).toEqual(['a', 'b', 'lead'])
    // Once for each that went through.
    expect(said.gulps).toBe(3)
    expect(said.busy).toEqual([true, false])
    const [x, y] = els.get('lead')!.style.transform.match(/-?[\d.]+/g)!.map(Number)
    expect(Math.hypot(x! - MOUTH.x, y! - MOUTH.y)).toBeLessThan(20)
    // Nothing left to give back; one that leaves later goes its usual way.
    engine.giveBack()
    engine.setScene(scene([{ ...TWO[1]!, bodies: TWO[1]!.bodies.slice(0, 1) }]))
    run(400)
    const [x2, y2] = els.get('q2')!.style.transform.match(/-?[\d.]+/g)!.map(Number)
    expect(Math.hypot(x2! - MOUTH.x, y2! - MOUTH.y)).toBeGreaterThan(100)
    expect(said.busy).toEqual([true, false])
  })

  it('lets one that is not asked about yet out again when what happened is replayed, and asks nothing then', () => {
    const { engine, said, handFor, pick, cat } = gated()
    pick('a', [300, 200])
    pointer('pointermove', 320, 210)
    pointer('pointermove', ...handFor('a', MOUTH.x, MOUTH.y))
    pointer('pointerup', ...handFor('a', MOUTH.x, MOUTH.y))
    run(10)
    engine.setFrozen(true)
    expect(said.held.at(-1)).toBeNull()
    run(200)
    expect(said.parted).toEqual([])
    expect(said.busy).toEqual([true, false])
    expect(cat('a')).toMatchObject({ body: false, attached: true })
  })

  /** The gate opens below where a stands, clear of it; held, a hangs a third of its size below the hand, and that is in the mouth. */
  function above() {
    const made = gated()
    const { host, cat } = made
    const drop = cat('a').size * 0.35, at = [cat('a').x, cat('a').y] as const
    const here = { x: at[0], y: at[1] + drop * 1.9, rx: 60, ry: drop }
    host.gateMouth = () => ({ ...here })
    return { ...made, at, here }
  }

  it('does not take one for hanging in its mouth by being picked up above it, before it was taken out and came back', () => {
    const { said, pick, at, here } = above()
    pick('a', at)
    pointer('pointermove', at[0] + 6, at[1] + 3)
    run(2)
    expect(said.near).toEqual(['near'])
    // The same one, taken out of the mouth and brought back to where that began.
    pointer('pointermove', at[0] + here.rx * 1.5, at[1])
    pointer('pointermove', at[0] + 6, at[1] + 3)
    expect(said.near.at(-1)).toBe('in')
    pointer('pointercancel', at[0] + 6, at[1] + 3)
    run(300)
    // Let go after no more than a nudge: nobody is asked anything.
    pick('a', at)
    pointer('pointermove', at[0] + 6, at[1] + 3)
    pointer('pointerup', at[0] + 6, at[1] + 3)
    run(60)
    expect(said.parted).toEqual([])
  })

  it('takes one that stands above it and is taken straight down into it', () => {
    const { said, pick, at, here } = above()
    const middle = [at[0], at[1] + here.ry * 0.9] as const
    pick('a', at)
    for (const share of [0.3, 0.6, 1]) pointer('pointermove', at[0], at[1] + (middle[1] - at[1]) * share)
    expect(said.near).toEqual(['near', 'in'])
    pointer('pointerup', ...middle)
    run(60)
    expect(said.parted).toEqual(['a'])
  })

  it('does not take one that stands in its mouth for hanging below it when picked up', () => {
    const { host, said, pick, cat } = gated()
    const drop = cat('a').size * 0.35, at = [cat('a').x, cat('a').y] as const
    host.gateMouth = () => ({ x: at[0], y: at[1], rx: 60, ry: drop / 1.5 })
    pick('a', at)
    // A quick first move up: its body is where it stood.
    pointer('pointermove', at[0], at[1] - drop)
    expect(said.near).toEqual(['near'])
    pointer('pointercancel', at[0], at[1] - drop)
  })

  it('does not take one that hangs just below its mouth when picked up for a nudge back up, but does once it was taken away', () => {
    const { host, said, pick, cat } = gated()
    const drop = cat('a').size * 0.35, ry = drop / 1.25, at = [cat('a').x, cat('a').y] as const
    host.gateMouth = () => ({ x: at[0], y: at[1], rx: 60, ry })
    pick('a', at)
    pointer('pointermove', at[0], at[1] + 6)
    pointer('pointermove', at[0], at[1] - ry * 0.3)
    expect(said.near).toEqual(['near'])
    pointer('pointermove', at[0], at[1] + ry * 0.6)
    pointer('pointermove', at[0], at[1] - ry * 0.3)
    expect(said.near).toEqual(['near', 'in'])
    pointer('pointercancel', at[0], at[1] - ry * 0.3)
  })

  it('takes one that is flung into the mouth with the very first move', () => {
    const { said, handFor, pick } = gated()
    pick('a', [300, 200])
    pointer('pointermove', ...handFor('a', MOUTH.x, MOUTH.y))
    expect(said.near).toEqual(['in'])
    pointer('pointerup', ...handFor('a', MOUTH.x, MOUTH.y))
    run(60)
    expect(said.parted).toEqual(['a'])
  })

  it('takes one at a time, and lets the others be dragged elsewhere meanwhile', () => {
    const { engine, said, handFor, pick, cat, scene } = gated()
    const into = (id: string) => {
      pick(id, [300, 200])
      pointer('pointermove', 320, 210)
      pointer('pointermove', ...handFor(id, MOUTH.x, MOUTH.y))
      run(2)
    }
    into('a')
    pointer('pointerup', ...handFor('a', MOUTH.x, MOUTH.y))
    run(60)
    // One inside: another is dragged, and the gate does not take it.
    into('q2')
    expect(cat('q2').held).toBe(true)
    pointer('pointerup', ...handFor('q2', MOUTH.x, MOUTH.y))
    run(60)
    expect(said.parted).toEqual(['a'])
    // Nor while the others of the project are still on their way in; the one that comes out is not caught again.
    engine.setScene(scene([TWO[1]!]))
    into('q2')
    pointer('pointerup', ...handFor('q2', MOUTH.x, MOUTH.y))
    run(400)
    expect(said.parted).toEqual(['a'])
    expect(said.busy).toEqual([true, false])
    // Closed behind them, it takes the next.
    into('q2')
    pointer('pointerup', ...handFor('q2', MOUTH.x, MOUTH.y))
    run(60)
    expect(said.parted).toEqual(['a', 'q2'])
  })

  it('does not take one that stands in its mouth for having been out, while it is busy with another', () => {
    const { engine, host, said, pick, cat } = gated()
    pick('a', [300, 200])
    const over = [MOUTH.x, MOUTH.y - cat('a').size * 0.35] as const
    pointer('pointermove', 320, 210)
    pointer('pointermove', ...over)
    pointer('pointerup', ...over)
    run(60)
    engine.giveBack()
    run(3)
    // The gate opens where b stands (it is asked for every time); b is picked up while a still comes out.
    const here = { x: cat('b').x, y: cat('b').y, rx: 60, ry: 80 }
    host.gateMouth = () => ({ ...here })
    const at = (d: number) => [here.x - here.rx * d, here.y - cat('b').size * 0.35] as const
    pick('b', at(0))
    pointer('pointermove', ...at(0.3))
    run(60)
    pointer('pointermove', ...at(0.2))
    pointer('pointerup', ...at(0.2))
    run(60)
    expect(said.parted).toEqual(['a'])
  })

  it('goes in and comes out at once with reduced motion', () => {
    vi.stubGlobal('matchMedia', () => ({ matches: true, addEventListener() {}, removeEventListener() {} }))
    const { engine, said, handFor, pick, cat } = gated()
    const home = engine.debug().targets.a!
    pick('a', [300, 200])
    pointer('pointermove', 320, 210)
    pointer('pointermove', ...handFor('a', MOUTH.x, MOUTH.y))
    run(1)
    pointer('pointerup', ...handFor('a', MOUTH.x, MOUTH.y))
    run(2)
    expect(said.parted).toEqual(['a'])
    engine.giveBack()
    run(3)
    expect(cat('a').x).toBeCloseTo(home.x, 0)
    expect(engine.running).toBe(false)
  })
})
