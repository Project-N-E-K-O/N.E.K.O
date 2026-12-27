/**
 * How a layout is written onto the canvas, standing still: what the page shows before the frame
 * loop is loaded (and all the time where it is not). The loop writes the same values the same
 * way, so taking over moves nothing.
 */
import { BASE_PX, BODY_Y, PAD_R, type Layout } from './arrange'
import { COS, PAD_N, SIN, padShape, padTarget, ringPath } from './pad'

export const r1 = (v: number) => Math.round(v * 10) / 10

/** A familiar drawn at `size` with the middle of its body at (x, y). */
export const catTransform = (x: number, y: number, size: number) =>
  `translate(${r1(x - size / 2)}px, ${r1(y - size * BODY_Y)}px) scale(${(size / BASE_PX).toFixed(4)})`

/** The same, turned about the middle of its body (one that goes into the gate, or comes out). */
export const turnedTransform = (x: number, y: number, size: number, degrees: number) =>
  `translate(${r1(x)}px, ${r1(y)}px) rotate(${r1(degrees)}deg) scale(${(size / BASE_PX).toFixed(4)}) translate(${-BASE_PX / 2}px, ${r1(-BASE_PX * BODY_Y)}px)`

/** What hangs on a familiar: its question mark at its shoulder, what it said above its head. */
export const hangTransform = (kind: string | undefined, p: { x: number; y: number; size: number; lift: number }) => kind === 'said'
  ? `translate(${r1(p.x)}px, ${r1(p.y - p.size * 0.62 - p.lift)}px) translate(-50%, -100%)`
  : `translate(${r1(p.x + p.size * 0.26)}px, ${r1(p.y - p.size * 0.5 - p.lift)}px) translate(-50%, -50%)`

/** A tag, by its middle; kept inside the canvas across (a tag is wider than its group on a narrow one). */
export const tagTransform = (x: number, y: number, w = 0, W = Infinity) =>
  `translate(${r1(Math.min(Math.max(x, w / 2 + 4), W - w / 2 - 4))}px, ${r1(y)}px) translate(-50%, -50%)`

/** The pad's middle and the size it is measured by, for a group as laid out. */
export function padRest(cats: Layout['cats'], s: number) {
  let sx = 0, sy = 0, ss = 0
  for (const c of cats) { sx += c.x; sy += c.y; ss += c.lead && c.size > s ? s : c.size }
  const base = ss / cats.length
  return { cx: sx / cats.length, cy: sy / cats.length + base * 0.08, base }
}

/** The circles a pad covers, from its middle: x, y, r of each member. */
export function padCircles(cats: Layout['cats'], s: number, cx: number, cy: number): number[] {
  const out: number[] = []
  for (const c of cats) {
    // A leader drawn larger is measured at everyone's size, with a little more pad around it.
    const larger = c.lead && c.size > s
    const b = larger ? s : c.size
    out.push(c.x - cx, c.y + b * 0.08 - cy, PAD_R * b * (larger ? 1.05 : 1))
  }
  return out
}

const XS = new Float64Array(PAD_N)
const YS = new Float64Array(PAD_N)
const R = new Float64Array(PAD_N)

/** Each group's pad at rest, as a path's `d`. */
export function stillPads(L: Layout): Map<string, string> {
  const out = new Map<string, string>()
  for (const g of L.groups) {
    if (!g.cats.length) continue
    const { cx, cy, base } = padRest(g.cats, L.s)
    padTarget(padCircles(g.cats, L.s, cx, cy), base * PAD_R * 0.9, padShape(g.key), R)
    for (let i = 0; i < PAD_N; i += 1) { XS[i] = cx + COS[i]! * R[i]!; YS[i] = cy + SIN[i]! * R[i]! }
    out.set(g.key, ringPath(XS, YS))
  }
  return out
}
