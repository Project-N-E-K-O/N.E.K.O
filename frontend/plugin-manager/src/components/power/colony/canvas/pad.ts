/**
 * The pad under a group: the outline of its members widened and rounded, not a circle.
 *
 * From the pad's middle, rays go out in PAD_N directions; along each, how far the farthest of the
 * circles around the members reaches. The largest of a ray and its neighbours covers every
 * member; the mean of a few neighbours rounds it off; the points are joined by a closed
 * Catmull-Rom curve. Every radius stays positive with the middle inside, so the curve never
 * crosses itself. The canvas draws this shape at once where nothing moves, and the engine makes
 * each radius a spring that follows it.
 */
import { seeded } from './arrange'

export const PAD_N = 64
export const ANG = new Float64Array(PAD_N)
export const COS = new Float64Array(PAD_N)
export const SIN = new Float64Array(PAD_N)
for (let i = 0; i < PAD_N; i += 1) {
  ANG[i] = (i / PAD_N) * Math.PI * 2
  COS[i] = Math.cos(ANG[i]!)
  SIN[i] = Math.sin(ANG[i]!)
}
const RAW = new Float64Array(PAD_N)
const WIDE = new Float64Array(PAD_N)

/**
 * The radius along each ray. `circles`: x, y, r of each member, from the pad's middle; `floor`: the
 * smallest radius; `shape`: the pad's own small irregularity (a factor per ray).
 */
export function padTarget(circles: ArrayLike<number>, floor: number, shape: Float64Array | null, out: Float64Array) {
  if (!circles.length) { out.fill(2); return }
  for (let i = 0; i < PAD_N; i += 1) {
    const ux = COS[i]!, uy = SIN[i]!
    let best = floor
    for (let k = 0; k < circles.length; k += 3) {
      const dx = circles[k]!, dy = circles[k + 1]!, r = circles[k + 2]!
      const along = dx * ux + dy * uy
      const perp2 = dx * dx + dy * dy - along * along
      const v = perp2 < r * r ? along + Math.sqrt(r * r - perp2) : along + r - (Math.sqrt(perp2) - r) * 1.2
      if (v > best) best = v
    }
    RAW[i] = best
  }
  for (let i = 0; i < PAD_N; i += 1) {
    WIDE[i] = Math.max(RAW[(i + PAD_N - 1) % PAD_N]!, RAW[i]!, RAW[(i + 1) % PAD_N]!)
  }
  for (let i = 0; i < PAD_N; i += 1) {
    let sum = 0
    for (let k = -2; k <= 2; k += 1) sum += WIDE[(i + k + PAD_N) % PAD_N]!
    // The pad's own irregularity on the rounded outline, never inside a member's own circle.
    out[i] = Math.max(RAW[i]!, (sum / 5) * (shape ? shape[i]! : 1))
  }
}

/** A pad's own small irregularity, the same for the same group every time. */
export function padShape(key: string): Float64Array {
  const rnd = seeded(`${key}:pad`)
  const ph = rnd() * 6.28
  const shape = new Float64Array(PAD_N)
  for (let i = 0; i < PAD_N; i += 1) shape[i] = 1 + 0.02 * Math.sin(ANG[i]! * 3 + ph)
  return shape
}

const r1 = (v: number) => Math.round(v * 10) / 10

/** PAD_N points joined by a closed Catmull-Rom curve, written as cubic Béziers for a path's `d`. */
export function ringPath(xs: ArrayLike<number>, ys: ArrayLike<number>): string {
  let d = `M${r1(xs[0]!)},${r1(ys[0]!)}`
  for (let i = 0; i < PAD_N; i += 1) {
    const i0 = (i + PAD_N - 1) % PAD_N, i2 = (i + 1) % PAD_N, i3 = (i + 2) % PAD_N
    d += `C${r1(xs[i]! + (xs[i2]! - xs[i0]!) / 6)},${r1(ys[i]! + (ys[i2]! - ys[i0]!) / 6)} ${r1(xs[i2]! - (xs[i3]! - xs[i]!) / 6)},${r1(ys[i2]! - (ys[i3]! - ys[i]!) / 6)} ${r1(xs[i2]!)},${r1(ys[i2]!)}`
  }
  return `${d}Z`
}

/** The radii as points around (cx, cy). */
export function ringPoints(cx: number, cy: number, r: ArrayLike<number>, xs: Float64Array, ys: Float64Array) {
  for (let i = 0; i < PAD_N; i += 1) { xs[i] = cx + COS[i]! * r[i]!; ys[i] = cy + SIN[i]! * r[i]! }
}

/**
 * One step of a set of springs towards their targets (split into steps of at most 1/60 s);
 * `snap`: straight there. Returns whether any is still moving.
 */
export function integrate(r: Float64Array, v: Float64Array, tgt: Float64Array, dt: number, snap: boolean, k: number, c: number): boolean {
  if (snap) { for (let i = 0; i < r.length; i += 1) { r[i] = tgt[i]!; v[i] = 0 } return false }
  const steps = Math.ceil(dt * 60 - 1e-6) || 1
  const h = dt / steps
  let moving = false
  for (let i = 0; i < r.length; i += 1) {
    let x = r[i]!, u = v[i]!
    const g = tgt[i]!
    for (let s = 0; s < steps; s += 1) {
      u += (k * (g - x) - c * u) * h
      x += u * h
    }
    if (x < 1) { x = 1; if (u < 0) u = 0 }
    r[i] = x; v[i] = u
    if (!moving && (Math.abs(u) > 0.6 || Math.abs(g - x) > 0.25)) moving = true
  }
  if (!moving) for (let i = 0; i < r.length; i += 1) { r[i] = tgt[i]!; v[i] = 0 }
  return moving
}

/** The highest point of the ring within a span across (relative to the middle); of the whole ring where none lies in it. */
export function topIn(xs: ArrayLike<number>, ys: ArrayLike<number>, cx: number, cy: number, x0: number, w: number): number {
  let top = Infinity, all = Infinity
  for (let i = 0; i < PAD_N; i += 1) {
    const y = ys[i]! - cy
    if (y < all) all = y
    if (Math.abs(xs[i]! - cx - x0) < w / 2 && y < top) top = y
  }
  return top === Infinity ? all : top
}
