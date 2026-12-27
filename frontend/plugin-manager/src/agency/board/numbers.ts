/** Amounts, shares and paces, as the board says them. */
import type { DailyAllowance } from './types'
import type { Words } from '../words'

const NARROW = new Map<string, Intl.NumberFormat>()
const PERCENT = new Map<string, Intl.NumberFormat>()
const PLAIN = new Map<string, Intl.NumberFormat>()
const WHOLE = new Map<string, Intl.NumberFormat>()
function kept(where: Map<string, Intl.NumberFormat>, locale: string, options: Intl.NumberFormatOptions) {
  const had = where.get(locale)
  if (had) return had
  const made = new Intl.NumberFormat(locale, options)
  where.set(locale, made)
  return made
}

/** A large amount in a few characters, as it is written where the user is: `12.2 万`, `122K`. */
export function amountWords(value: number, locale: string): string {
  const amount = Math.max(0, value)
  let parts = kept(NARROW, locale, { notation: 'compact', maximumFractionDigits: 1 }).formatToParts(amount)
  // From three digits on the tenth says nothing any more: `5568 万`, not `5567.5 万`.
  if (parts.filter((part) => part.type === 'integer').reduce((digits, part) => digits + part.value.length, 0) > 2) {
    parts = kept(WHOLE, locale, { notation: 'compact', maximumFractionDigits: 0 }).formatToParts(amount)
  }
  // Chinese: a number and the word after it stand a little apart, as everywhere on these pages.
  const apart = locale.startsWith('zh') ? ' ' : ''
  return parts.map((part, index) => (part.type === 'compact' && parts[index - 1]?.type !== 'literal' ? `${apart}${part.value}` : part.value)).join('')
}
/** How many requests, in words: the form goes by the number, and the number is written as the language writes it. */
export const requestWords = (count: number, locale: string, { n }: Pick<Words, 'n'>) => n('board.usage.requests', count, { shown: countWords(count, locale) })
/** Chinese, Japanese and Korean: 3400, but 12,000 (`min2`, which the types of this version do not know). The others as they write it. */
export const countWords = (value: number, locale: string) => kept(PLAIN, locale, { maximumFractionDigits: 0, ...(/^(zh|ja|ko)/.test(locale) && { useGrouping: 'min2' as unknown as boolean }) }).format(value)

/** A share of a whole. Something is never nothing, and not quite all of it never all. */
export function shareWords(share: number, locale: string): string {
  const whole = Math.round(share * 100)
  const said = share > 0 && whole === 0 ? 1 : share < 1 && whole >= 100 ? 99 : whole
  return `${share > 0 && whole === 0 ? '<' : ''}${kept(PERCENT, locale, { style: 'percent', maximumFractionDigits: 0 }).format(said / 100)}`
}
export function rateWords(rate: number, locale: string): string {
  return rate < 10 ? kept(NARROW, locale, { notation: 'compact', maximumFractionDigits: 1 }).format(rate) : countWords(rate, locale)
}
export const shareOf = (part: number, whole: number) => (whole > 0 ? Math.max(0, part / whole) : 0)

/** How an amount that is running out is drawn: plain, nearly there, gone. */
export type Tone = 'plain' | 'high' | 'full'
export const toneOf = (share: number): Tone => (share >= 1 ? 'full' : share >= 0.8 ? 'high' : 'plain')

export interface Standing {
  /** Of the part of it that is used up the furthest. */
  share: number
  elapsed: number
  /** How far ahead of an even pace, as a share of the whole; below 0 behind it. */
  ahead: number
  /** When it is used up at the pace it had so far; null where it lasts. */
  goneAt: number | null
  state: 'gone' | 'fast' | 'even' | 'slow'
}
/** This early in the day nothing can be said of a pace. */
const TOO_EARLY = 0.04
const EVEN = 0.03
/** How a day's allowance stands beside an even pace: as much of it used as of the day is over. */
export function standingOf(daily: DailyAllowance, now: number): Standing | null {
  const part = daily.parts.find((each) => each.of === daily.tightest) ?? daily.parts[0]
  if (!part) return null
  const share = shareOf(part.used, part.limit)
  const { elapsed } = daily
  const ahead = share - elapsed
  if (daily.exceeded || share >= 1) return { share, elapsed, ahead, goneAt: now, state: 'gone' }
  const length = elapsed < 1 ? Math.max(0, daily.resets_at - now) / (1 - elapsed) : 0
  const gone = share > 0 ? elapsed / share : Infinity
  const early = elapsed < TOO_EARLY
  return {
    share, elapsed, ahead,
    goneAt: !early && gone < 1 ? now + (gone - elapsed) * length : null,
    state: early || Math.abs(ahead) <= EVEN ? 'even' : ahead > 0 ? 'fast' : 'slow',
  }
}
