/**
 * How much can be said to a familiar at once. The host counts it by its own measure and refuses what is more (`too_long`,
 * `AGENCY_COMMISSION_TEXT_MAX_TOKENS`); what is made out here is about the same, for a word before it is sent.
 */
export const MOST = 4000

/** How much one character is, about, by what it is of: the first that it is no later than. */
const WEIGHTS: readonly (readonly [upTo: number, weight: number])[] = [
  [0x7f, .24], [0x36f, .5], [0x52f, .28], [0x2fff, .8], [0x303f, .9], [0x33ff, .75], [0x9fff, .8], [0xabff, .8], [0xd7ff, .72],
]
export function measured(text: string): number {
  let sum = 0
  for (const each of text) sum += WEIGHTS.find(([upTo]) => each.codePointAt(0)! <= upTo)?.[1] ?? .9
  return sum
}
