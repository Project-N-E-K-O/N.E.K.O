/**
 * Where the user moved the groups to, kept by the host (`/console/colony/layout`): the same store
 * that once kept a spot per familiar, now under keys of their own, one per group.
 *
 * A key is `colony.group:` and the group's key (`project:<name>`, `loose`, `channels`); one that
 * would be longer than the host keeps (128) is cut to the start of the name and a hash of all of
 * it. The value is where the middle of the group stands, as a percentage of the canvas across and
 * down: the canvas may be another size next time. Keys without the prefix are what the old colony
 * kept per familiar; they are neither read nor moved over.
 */
import { clamp, hash, type Pt } from './arrange'

export const PLACE_PREFIX = 'colony.group:'
/** The longest key the host keeps (`nekopower/host/colony_layout.py`). */
export const PLACE_KEY_MAX = 128

/** The host's key for a group. */
export function placeKey(group: string): string {
  // As the host keeps it: without white space at either end.
  const whole = `${PLACE_PREFIX}${group}`.trim()
  if (whole.length <= PLACE_KEY_MAX) return whole
  const tail = `#${hash(group).toString(36)}`
  let cut = PLACE_KEY_MAX - tail.length
  // Not between the two halves of a character beyond the basic plane: half of one is no text the host can write.
  const code = whole.charCodeAt(cut - 1)
  if (code >= 0xD800 && code <= 0xDBFF) cut -= 1
  return `${whole.slice(0, cut)}${tail}`
}

export const isPlaceKey = (key: string) => key.startsWith(PLACE_PREFIX)

const round2 = (v: number) => Math.round(v * 100) / 100

/** A point of the canvas (pixels) as the host keeps it: percentages, two decimals, within 0 and 100. */
export function toPercent(p: Pt, W: number, H: number): Pt {
  return { x: round2(clamp((100 * p.x) / Math.max(W, 1), 0, 100)), y: round2(clamp((100 * p.y) / Math.max(H, 1), 0, 100)) }
}

/** What the host kept, back to a point of a canvas of this size (pixels). */
export function fromPercent(p: Pt, W: number, H: number): Pt {
  return { x: (clamp(p.x, 0, 100) / 100) * W, y: (clamp(p.y, 0, 100) / 100) * H }
}

/** The places of the groups among what the host keeps: only keys of this kind, only real numbers. */
export function placesOf(positions: Record<string, unknown> | null | undefined): Record<string, Pt> {
  const out: Record<string, Pt> = {}
  for (const [key, value] of Object.entries(positions ?? {})) {
    if (!isPlaceKey(key) || !value || typeof value !== 'object') continue
    const { x, y } = value as { x?: unknown; y?: unknown }
    if (typeof x === 'number' && typeof y === 'number' && Number.isFinite(x) && Number.isFinite(y)) {
      out[key] = { x: clamp(x, 0, 100), y: clamp(y, 0, 100) }
    }
  }
  return out
}

/** Whether a place moved enough to be worth sending again (percent). */
export const movedPlace = (a: Pt | undefined, b: Pt) => !a || Math.abs(a.x - b.x) > 0.05 || Math.abs(a.y - b.y) > 0.05
