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
    linesEl: () => null, gateEl: () => null, held() {}, gateOver() {}, parted() {}, moved: () => { told.moved += 1 }, gone() {},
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
})
